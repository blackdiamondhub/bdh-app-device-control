/* BlackDiamondHub editor chrome around the Floorplan Studio port (design v3):
 * the dark theme, the status and Publish in the top bar, the Publish check,
 * the stale and error states, the icon picker, the properties panels for a
 * floor, room, door or window, piece of furniture and device, and the
 * plan-scene hooks that draw device pins, the trace photo and the wall-screen
 * marker. bdh-shell.js owns the rest of the frame (floor tabs, rail,
 * palettes, status bar). Not part of Floorplan Studio; see FORK.md.
 *
 * Loaded before api.js, store.js, canvas.js, panels.js and main.js, so every
 * use of Store, Canvas, Panels, API, FPSMain and BDHAdapter is at call time. */
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const dialog = (msg, opts) => (window.bdh ? window.bdh.confirm(msg, opts) : Promise.resolve(false));
  /* The forked panels ask through this instead of the browser's native dialog. */
  window.BDHDialog = { confirm: dialog };
  const plural = (n, one, many) => n + ' ' + (n === 1 ? one : (many || one + 's'));
  const lc = (s) => String(s || '').toLowerCase();
  const tablet = () => window.innerWidth <= 1300;

  /* ---------- theme: the approved dark look ---------- */

  const UI = {
    appBg: '#0f141c', panelBg: '#121925', panelBorder: '#2a3546', ink: '#e8eef5', inkSoft: '#9aa8bd',
    accent: '#5ba4e6', accentInk: '#06121f', danger: '#ff6b6b', railBg: '#0d131c', swatchRing: '#4a5d7a', scrim: '#000000',
  };
  const PLAN = {
    sheet: '#0b1018', floorWood: '#1a2230', floorTile: '#1a2230', floorMarble: '#1a2230', floorOutdoor: '#141a23',
    floorDefault: '#1a2230', wallThick: '#b6c1d1', wallThin: '#7d8aa0', aperture: '#0b1018', apertureGlass: '#7cc4ff',
    furnFill: '#1f2938', furnLine: '#5c6b83', gridLine: '#151d2a', gridLineStrong: '#1a2433', roomLabel: '#8c9ab0',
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

  /* ---------- small UI kit, shared with bdh-shell.js ---------- */

  const IC = {
    room: '<rect x="4" y="4" width="16" height="16" rx="1.5"/>',
    shape: '<path d="M4 4h10v6h6v10H4z"/>',
    door: '<path d="M5 20V4h9v16"/><path d="M14 20a9 9 0 0 0-9-9" stroke-dasharray="2 2"/><path d="M3 20h18"/>',
    window: '<rect x="4" y="6" width="16" height="12" rx="1"/><path d="M12 6v12M4 12h16"/>',
    sofa: '<path d="M4 11V8a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v3"/><path d="M3 11h4v4h10v-4h4v7H3z"/>',
    bulb: '<path d="M9 18h6M10 21h4"/><path d="M12 3a6 6 0 0 0-3.5 10.9c.6.5 1 1.2 1 2.1h5c0-.9.4-1.6 1-2.1A6 6 0 0 0 12 3z"/>',
    layers: '<path d="M12 3 3 8l9 5 9-5z"/><path d="M3 13l9 5 9-5"/>',
    picture: '<rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="9" cy="10" r="1.8"/><path d="M21 16l-5-5-9 8"/>',
    undo: '<path d="M9 7 4 12l5 5"/><path d="M4 12h11a5 5 0 0 1 0 10h-2"/>',
    redo: '<path d="m15 7 5 5-5 5"/><path d="M20 12H9a5 5 0 0 0 0 10h2"/>',
    eye: '<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
    eyeoff: '<path d="M3 3l18 18"/><path d="M10.6 5.1A10 10 0 0 1 12 5c6.4 0 10 7 10 7a17 17 0 0 1-3.2 4"/><path d="M6.6 6.6A17 17 0 0 0 2 12s3.6 7 10 7a9.6 9.6 0 0 0 5.4-1.6"/>',
    edit: '<path d="M4 20h4L19 9l-4-4L4 16z"/>',
    rotate: '<path d="M20 12a8 8 0 1 1-2.3-5.7"/><path d="M20 4v5h-5"/>',
    flip: '<path d="M12 3v18" stroke-dasharray="2 2"/><path d="M9 7 4 17h5z"/><path d="m15 7 5 10h-5z"/>',
    flipv: '<path d="M3 12h18" stroke-dasharray="2 2"/><path d="M7 9 17 4v5z"/><path d="m7 15 10 5v-5z"/>',
    copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3"/>',
    trash: '<path d="M4 7h16M10 11v6M14 11v6"/><path d="M6 7l1 13h10l1-13M9 7V4h6v3"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    minus: '<path d="M5 12h14"/>',
    search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-4-4"/>',
    link: '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1"/><path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>',
    unlink: '<path d="M15 5.3a4 4 0 0 1 3.7 6.7l-1.5 1.5M9 18.7a4 4 0 0 1-3.7-6.7l1.5-1.5"/><path d="M4 4l16 16"/>',
    warn: '<path d="M12 3 2 20h20z"/><path d="M12 10v4M12 17.5v.5"/>',
    grip: '<path d="M9 6h.01M15 6h.01M9 12h.01M15 12h.01M9 18h.01M15 18h.01" stroke-width="3"/>',
    up: '<path d="m6 15 6-6 6 6"/>', down: '<path d="m6 9 6 6 6-6"/>',
    left: '<path d="m15 6-6 6 6 6"/>', right: '<path d="m9 6 6 6-6 6"/>',
    check: '<path d="m5 12 5 5 9-10"/>', x: '<path d="M6 6l12 12M18 6 6 18"/>',
    grid: '<path d="M4 4h16v16H4zM4 10h16M4 15h16M10 4v16M15 4v16" stroke-width="1.4"/>',
    fit: '<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>',
    hand: '<path d="M8 13V5.5a1.5 1.5 0 0 1 3 0V11M11 10V4.5a1.5 1.5 0 0 1 3 0V11M14 10.5V6a1.5 1.5 0 0 1 3 0v8a7 7 0 0 1-7 7h-.5A6.5 6.5 0 0 1 4 15.5L3 13a1.5 1.5 0 0 1 2.6-1.4L8 14"/>',
    pin: '<circle cx="12" cy="10" r="3"/><path d="M12 21s-7-6.2-7-11a7 7 0 0 1 14 0c0 4.8-7 11-7 11z"/>',
    list: '<path d="M4 6h16M4 12h16M4 18h10"/>',
    shapes: '<circle cx="7" cy="7" r="3.2"/><rect x="13.8" y="3.8" width="6.4" height="6.4" rx="1"/><path d="M7 13.5l4 6.5H3z"/><circle cx="17" cy="17" r="3.2"/>',
    lock: '<rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
    upload: '<path d="M12 16V4M7 9l5-5 5 5"/><path d="M4 16v4h16v-4"/>',
    publish: '<path d="M12 15V4M7.5 8.5 12 4l4.5 4.5"/><path d="M5 20h14"/>',
    history: '<path d="M4 12a8 8 0 1 0 2.3-5.7L4 8.6"/><path d="M4 4v4.6h4.6"/><path d="M12 8v4.5l3 2"/>',
    reload: '<path d="M20 12a8 8 0 1 1-2.3-5.7"/><path d="M20 4v5h-5"/>',
    chev: '<path d="m6 9 6 6 6-6"/>',
    more: '<circle cx="5" cy="12" r="1.2"/><circle cx="12" cy="12" r="1.2"/><circle cx="19" cy="12" r="1.2"/>',
    screen: '<rect x="3" y="4" width="18" height="12" rx="1.5"/><path d="M9 20h6M12 16v4"/>',
  };
  const ic = (n) => '<svg class="i" viewBox="0 0 24 24" aria-hidden="true">' + (IC[n] || '') + '</svg>';

  /* An element from a tag, attributes and children (strings are text). */
  function h(tag, attrs, ...kids) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v == null || v === false) continue;
      if (k === 'html') e.innerHTML = v;
      else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
      else e.setAttribute(k, v === true ? '' : v);
    }
    for (const c of kids.flat()) if (c != null && c !== false) e.append(c.nodeType ? c : document.createTextNode(String(c)));
    return e;
  }
  const btn = (cls, icon, label, onclick, extra) => h('button', Object.assign({ type: 'button', class: cls, onclick, html: (icon ? ic(icon) : '') + esc(label) }, extra || {}));

  /* A segmented control: options [[value, label, disabled?]]. */
  function seg(options, value, onpick, label) {
    return h('div', { class: 'seg', role: 'group', 'aria-label': label || null },
      options.map(([v, text, dis]) => h('button', { type: 'button', 'aria-pressed': String(v === value), disabled: !!dis,
        onclick: () => { if (v !== value) onpick(v); } }, text)));
  }
  /* A toggle row: a 56 px button with a switch, text 17 px. */
  function trow(title, small, on, onflip, disabled) {
    return h('button', { type: 'button', class: 'trow', role: 'switch', 'aria-checked': String(!!on), 'aria-disabled': disabled ? 'true' : null,
      onclick: () => { if (!disabled) onflip(!on); } },
      h('div', null, title, small ? h('small', null, small) : null), h('span', { class: 'tog' }));
  }
  const lbl = (t) => h('div', { class: 'lbl' }, t);
  const note = (t, cls) => h('div', { class: 'note' + (cls ? ' ' + cls : '') }, t);
  const hr = () => h('div', { class: 'hr' });
  /* A device row: the round or square icon, name and a small line. */
  function devRow(d, sub, tail, cls, onclick) {
    const st = d.status || deviceStatus(d.entity);
    const icCls = 'ic' + (d.kind !== 'light' ? ' sq' : '') + (!d.entity ? ' unl' : '') + (st === 'missing' ? ' bad' : st === 'unavailable' ? ' amb' : '');
    // The full name and entity on hover: a narrow list cuts them short (#55).
    const full = [...new Set([d.name, d.entity].filter(Boolean))].join('\n') || null;
    return h(onclick ? 'button' : 'div', { type: onclick ? 'button' : null, class: 'li' + (cls ? ' ' + cls : ''), onclick, title: full },
      h('span', { class: icCls, html: BDHPlanIcons.svg(d.icon || 'switch', '') }),
      h('div', { class: 'tx' }, h('span', { class: 'nm' }, d.name || d.entity || 'Device'),
        h('small', null, breakable(sub != null ? sub : (d.entity || 'Not linked to Home Assistant')))),
      tail || null);
  }
  /* The small line wraps where an id or a list breaks naturally: after a
   * '.' or '_' and before ' · ', never in the middle of a word (#55). */
  function breakable(t) {
    const out = [];
    for (const part of String(t).split(/(?<=[._])|(?= \u00b7 )/)) {
      if (out.length) out.push(h('wbr'));
      out.push(part);
    }
    return out;
  }

  /* A modal over the editor: returns {box, close}. */
  function modal(title, build, opts) {
    closeModal();
    const scrim = h('div', { class: 'xscrim', onclick: () => close() });
    const box = h('div', { class: 'xmodal', role: 'dialog', 'aria-modal': 'true', 'aria-label': title });
    if (opts && opts.width) box.style.width = 'min(' + opts.width + 'px, calc(100vw - 32px))';
    box.append(h('h3', null, title, btn('ib', 'x', '', () => close(), { 'aria-label': 'Close' })));
    const close = () => { scrim.remove(); box.remove(); openModal = null; document.removeEventListener('keydown', onKey, true); };
    const onKey = (ev) => { if (ev.key === 'Escape') { ev.stopPropagation(); close(); } };
    document.addEventListener('keydown', onKey, true);
    build(box, close);
    document.body.append(scrim, box);
    openModal = { close };
    return { box, close };
  }
  let openModal = null;
  function closeModal() { if (openModal) openModal.close(); }

  function toast(msg, isErr) {
    if (window.Panels && Panels.toast) Panels.toast(msg, isErr);
  }

  window.BDHUI = { IC, ic, h, btn, seg, trow, lbl, note, hr, devRow, modal, closeModal, esc, plural, toast, tablet };

  /* ---------- devices, as the admin thinks of them ----------
   *
   * A device can have several pins (one per sconce), sit on a window (a
   * shade) or have no pin at all (More controls only). Everything that edits
   * a device goes through these, so its pins never disagree. */

  const LIGHT_ICONS = ['ceiling', 'pendant', 'chandelier', 'chandelier_ring', 'sconce', 'track', 'strip', 'stair', 'lamp', 'fireplace', 'flood'];
  const OTHER_ICONS = ['shade', 'fan', 'heater', 'switch'];
  const ICON_NAME = { ceiling: 'Ceiling', pendant: 'Pendant', chandelier: 'Chandelier', chandelier_ring: 'Ring chandelier', sconce: 'Sconce', track: 'Track',
    strip: 'Strip / under-cabinet', stair: 'Stair tread', lamp: 'Lamp', fireplace: 'Fireplace', flood: 'Flood', shade: 'Shade / screen',
    fan: 'Fan / exhaust', heater: 'Heater', switch: 'Switch' };
  const KIND_DEFAULT_ICON = { light: 'ceiling', shade: 'shade', fan: 'fan', heater: 'heater', switch: 'switch' };
  /* The kind each icon stands for: a light icon makes a light, the others
   * are named after their kind. */
  const iconKind = (g) => (LIGHT_ICONS.includes(g) ? 'light' : g);
  /* Which Home Assistant domains each kind may be linked to: schema.KIND_DOMAINS
   * (test_plan checks they match). */
  const KIND_DOMAINS = { light: ['light', 'switch'], shade: ['cover'], fan: ['fan', 'switch'], heater: ['switch'], switch: ['switch'] };
  const KIND_WORD = { light: 'a light', shade: 'a shade', fan: 'a fan', heater: 'a heater', switch: 'a switch' };

  const S = () => Store.S;
  /* A fireplace (#35): the surround at the item's own size, with the firebox
   * toward its front (the bottom edge before turning), like the guest plan. */
  if (window.Shapes && Shapes.FURNITURE && !Shapes.FURNITURE.fireplace) {
    Shapes.FURNITURE.fireplace = (c) => {
      const fx = c.X + c.W * 0.15, fy = c.Y + c.H * 0.3, fw = c.W * 0.7, fh = c.H * 0.55;
      const cx = fx + fw / 2, base = fy + fh, r = Math.min(fw, fh);
      return [
        { tag: 'rect', attrs: { x: c.X, y: c.Y, width: c.W, height: c.H, rx: 2, fill: c.fill, stroke: c.line, 'stroke-width': 1.4 } },
        { tag: 'rect', attrs: { x: fx, y: fy, width: fw, height: fh, rx: 1, fill: c.line, opacity: 0.16, stroke: c.line, 'stroke-width': 1 } },
        { tag: 'path', attrs: { d: `M ${cx - r * 0.3} ${base} C ${cx - r * 0.35} ${base - r * 0.4} ${cx - r * 0.05} ${base - r * 0.55} ${cx} ${base - r * 0.85}` +
          ` C ${cx + r * 0.1} ${base - r * 0.5} ${cx + r * 0.38} ${base - r * 0.38} ${cx + r * 0.3} ${base} Z`, fill: c.line, opacity: 0.55 } },
      ];
    };
  }
  const entity = (eid) => (S().entities || []).find((e) => e.entity_id === eid) || null;
  /* missing: HA answered and has no such entity. unavailable: HA has it,
   * but it isn't responding. */
  function deviceStatus(eid) {
    if (!eid) return 'unlinked';
    const e = entity(eid);
    if (!e) return API.state.haOk ? 'missing' : 'unknown';
    if (e.state === 'unavailable' || e.state === 'unknown') return 'unavailable';
    return 'ok';
  }
  /* The preloaded entity list holds lights, shades and fans only; a switch
   * found by searching wasn't in it, so its pin read "missing" until the
   * page reloaded (#37). Whatever the admin picks joins the list. */
  function rememberEntity(e) {
    if (!e || !e.entity_id) return;
    const list = S().entities = S().entities || [];
    if (!list.some((x) => x.entity_id === e.entity_id)) list.push(Object.assign({}, e));
  }
  /* The icon a device with no saved icon shows: the server's rule on its
   * name (label), the same answer the guest plan gets (#71). */
  let GUESS = null;
  function suggestedIcon(eid, kind, name) {
    if (GUESS === null) {
      const kw = (JSON.parse((document.getElementById('fpe-boot') || {}).textContent || '{}').icon_keywords) || null;
      GUESS = kw ? BDHAdapter.iconGuesser(kw) : false;
    }
    if (GUESS) {
      // The rule reads the name: a caller without one (an old call site)
      // falls back to the entity's own name, never to no name at all.
      const e = name == null && eid ? entity(eid) : null;
      return GUESS.suggest(kind, name != null ? name : (e && e.name) || eid || '', eid || '');
    }
    const e = eid && entity(eid);
    const g = e && e.icon;
    const pool = kind === 'light' ? LIGHT_ICONS : OTHER_ICONS;
    if (g && pool.includes(g)) return g;
    return KIND_DEFAULT_ICON[kind] || 'switch';
  }
  const shownIcon = (b, eid, name) => (b.icon && BDHAdapter.ICON_NAMES.includes(b.icon) ? b.icon : suggestedIcon(eid, b.kind || 'light', name));

  function newDeviceId() {
    return BDHAdapter.uuidFrom('new:' + Date.now() + ':' + Math.random() + ':' + (performance.now ? performance.now() : 0));
  }

  /* Every device on the plan: {id, kind, entity, name, icon, b, pins: [{floor, item}], shade: {floor, op}|null, loose|null}. */
  function allDevices() {
    const out = new Map();
    const P = S().project;
    // The device's saved home floor (b.floor), not the floor a pin happens
    // to be on; a device placed in this session has none yet.
    const home = (b, f) => (b && b.floor && (P.floors || []).find((x) => x.id === b.floor)) || f;
    for (const f of P.floors || []) {
      for (const it of f.items || []) {
        if (it.kind === 'furniture') continue;
        const b = (it.props && it.props.bdh) || {};
        const id = b.device || 'item:' + it.id;
        let d = out.get(id);
        if (!d) {
          d = { id, kind: b.kind || kindOfItem(it), entity: it.entity || null, name: it.name || it.entity || 'Device', b, pins: [], shade: null, loose: null, floor: home(b, f) };
          d.icon = shownIcon(Object.assign({ kind: d.kind }, b), d.entity, d.name);
          out.set(id, d);
        }
        d.pins.push({ floor: f, item: it });
      }
      for (const op of f.openings || []) {
        const sh = op.bdh && op.bdh.shade;
        if (!sh || !sh.entity_id) continue;
        const id = sh.device || 'op:' + op.id;
        out.set(id, { id, kind: 'shade', entity: sh.entity_id, name: sh.label || sh.entity_id, b: sh, pins: [], shade: { floor: f, op }, loose: null, floor: home(sh, f),
          icon: shownIcon(Object.assign({ kind: 'shade' }, sh), sh.entity_id, sh.label || sh.entity_id) });
      }
    }
    for (const l of P.bdhLoose || []) {
      if (out.has(l.id)) continue;
      const f = (P.floors || []).find((x) => x.id === l.floor) || (P.floors || [])[0];
      out.set(l.id, { id: l.id, kind: l.kind, entity: l.entity_id, name: l.label || l.entity_id, b: l, pins: [], shade: null, loose: l, floor: f,
        icon: shownIcon(l, l.entity_id, l.label || l.entity_id) });
    }
    for (const d of out.values()) d.status = deviceStatus(d.entity);
    return [...out.values()];
  }
  function kindOfItem(it) {
    if (it.kind === 'fixture') return 'light';
    return BDHAdapter.DEVICE_KIND[it.kind + '.' + it.type] || 'switch';
  }
  const deviceById = (id) => allDevices().find((d) => d.id === id) || null;

  /* Change fields on every pin, window and loose entry of one device. */
  function setDevice(id, patch, what) {
    Store.mutate((P) => {
      for (const f of P.floors || []) {
        for (const it of f.items || []) {
          const b = it.props && it.props.bdh;
          if (b && (b.device === id || 'item:' + it.id === id)) applyDevice(it, b, patch);
        }
        for (const op of f.openings || []) {
          const sh = op.bdh && op.bdh.shade;
          if (sh && (sh.device === id || 'op:' + op.id === id)) applyShade(sh, patch);
        }
      }
      for (const l of P.bdhLoose || []) if (l.id === id) applyLoose(l, patch);
    }, what || 'change device');
  }
  function applyDevice(it, b, patch) {
    for (const [k, v] of Object.entries(patch)) {
      if (k === 'entity') it.entity = v;
      else if (k === 'name') it.name = v;
      else b[k] = v;
    }
    if (b.hidden) b.in_more_controls = false;
    // A new kind is a new pin type too: the saved kind is read off it.
    if (patch.kind) {
      const key = pinType(b.kind, b.icon).split('.');
      it.kind = key[0];
      it.type = key[1];
    }
  }
  function pinType(kind, icon) {
    return kind === 'light' ? 'fixture.' + (BDHAdapter.ICON_FIXTURE[icon] || 'spot') : BDHAdapter.KIND_TYPE[kind] || 'device.wall_switch';
  }
  function applyShade(sh, patch) {
    for (const [k, v] of Object.entries(patch)) {
      if (k === 'entity') sh.entity_id = v;
      else if (k === 'name') sh.label = v;
      else sh[k] = v;
    }
    if (sh.hidden) sh.in_more_controls = false;
  }
  function applyLoose(l, patch) {
    for (const [k, v] of Object.entries(patch)) {
      if (k === 'entity') l.entity_id = v;
      else if (k === 'name') l.label = v;
      else l[k] = v;
    }
    if (l.hidden) l.in_more_controls = false;
  }
  /* Take a device off the plan: its pins go, a shade leaves its window. A
   * device in More controls stays there as a loose entry. */
  function removeDevice(id, keepLoose) {
    const d = deviceById(id);
    if (!d) return;
    Store.mutate((P) => {
      for (const f of P.floors || []) {
        f.items = (f.items || []).filter((it) => !(it.props && it.props.bdh && (it.props.bdh.device === id || 'item:' + it.id === id)));
        for (const op of f.openings || []) if (op.bdh && op.bdh.shade && (op.bdh.shade.device === id || 'op:' + op.id === id)) op.bdh.shade = null;
      }
      P.bdhLoose = (P.bdhLoose || []).filter((l) => l.id !== id);
      if (keepLoose && d.entity) {
        P.bdhLoose.push({ id: UUIDish(id), kind: d.kind, entity_id: d.entity, label: d.name, icon: d.b.icon == null ? null : d.b.icon,
          floor: d.floor ? d.floor.id : null, counts_as: d.b.counts_as || 'inside', in_floor_off: !!d.b.in_floor_off,
          hidden: !!d.b.hidden, in_more_controls: !d.b.hidden });
      }
    }, 'remove device');
    Store.select(null);
  }
  const UUIDish = (id) => (/^[0-9a-f-]{36}$/i.test(id) ? id : newDeviceId());

  /* ---------- top bar status ---------- */

  const boot = JSON.parse(($('fpe-boot') || {}).textContent || '{}');
  let saveState = 'clean';
  let settleTimer = null;

  function planEmpty() {
    const P = S() && S().project;
    if (!P) return true;
    return !(P.floors || []).some((f) => (f.rooms || []).length || (f.items || []).length);
  }
  function statusInfo() {
    const st = (API.state && API.state.status) || boot.status || {};
    if (saveState === 'retrying') return { cls: 'bad', long: 'Draft not saved \u2014 retrying', short: 'Retrying' };
    if (saveState === 'stale' || saveState === 'error') return { cls: 'bad', long: 'Not saved', short: 'Not saved' };
    if (saveState === 'saving' || saveState === 'dirty') return { cls: 'saving', long: 'Saving\u2026', short: 'Saving\u2026' };
    if (planEmpty() && !st.published) return { cls: 'none', long: 'Nothing to publish yet', short: 'Nothing yet' };
    if (!st.published || st.unpublished_changes) return { cls: '', long: 'Draft saved \u00b7 not published', short: 'Draft saved' };
    return { cls: 'ok', long: 'Published', short: 'Published' };
  }
  function publishBlocked() {
    const st = (API.state && API.state.status) || {};
    if (saveState !== 'clean') return true;
    if (planEmpty()) return true;
    if (st.published && !st.unpublished_changes) return true;
    return false;
  }
  function paintStatus() {
    const el = $('bdhStatus');
    if (!el) return;
    const s = statusInfo();
    el.className = s.cls;
    el.replaceChildren(h('span', { class: 'dot' }), h('span', { class: 'long' }, s.long), h('span', { class: 'short' }, s.short));
    const p = $('bdhPublish');
    if (p) {
      p.disabled = publishBlocked();
      const st = (API.state && API.state.status) || {};
      p.title = p.disabled ? (saveState !== 'clean' ? 'Wait for the draft to save' : planEmpty() ? 'Draw something first'
        : st.published && !st.unpublished_changes ? 'Guests already see this version' : '') : 'Publish the draft for guests';
    }
    if (window.BDHShell) BDHShell.refreshChrome();
  }

  function staleBanner() {
    const ov = $('xov');
    if (!ov || ov.querySelector('.banner')) return;
    ov.append(h('div', { class: 'banner', role: 'alert' },
      h('span', { html: ic('warn') }),
      h('span', null, 'This plan was changed in another window. Reload to get the latest version. Your last change here wasn\u2019t saved.'),
      btn('pbtn pri', 'reload', 'Reload', () => { leave(); })));
  }

  /* Validator answers in plain words: the server names the field by a JSON
   * path; say which room, device or door it is and what's wrong. */
  function plainErrors(errors, doc) {
    return (errors || []).slice(0, 3).map((x) => BDHAdapter.plainError(x.path, x.error, doc || API.state.doc || {}));
  }

  function saveFailed(e) {
    if (e.status === 409) { staleBanner(); paintStatus(); return; }
    if (e.status === 400 && e.body && e.body.errors) {
      toast('Not saved. ' + plainErrors(e.body.errors, e.doc).join(' \u00b7 '), true);
      return;
    }
    if (e.status === 422) { toast(e.message, true); return; }
    toast('Not saved: ' + e.message, true);
  }

  /* A save the network or the hub dropped: main.js keeps the work and
   * retries with backoff; say so once per run of failures. */
  function saveRetrying() {
    toast('Draft not saved \u2014 retrying', true);
  }

  /* Anything the server hasn't acknowledged, including a save in flight
   * (the indicator reads "Saving…", not dirty, then). */
  function unsavedWork() {
    return !!(S().dirty || (window.FPSMain && FPSMain.unsaved && FPSMain.unsaved()));
  }
  function leave(href) {
    S().dirty = false;
    S().leaving = true;
    if (href) window.location.href = href; else window.location.reload();
  }

  async function refreshStatus() {
    try {
      const r = await API.req(API.url('statusUrl'));
      API.state.status = r.status || r;
    } catch (e) { /* the next save brings it */ }
    paintStatus();
  }

  async function discard(afterClose) {
    const yes = await dialog('Discard your draft? The editor goes back to the plan guests see now.', { ok: 'Discard draft', danger: true });
    if (!yes) return;
    try {
      await API.req(API.url('discardUrl'), { method: 'POST', body: JSON.stringify({ base_revision: API.state.revision }) });
      if (afterClose) afterClose();
      leave();
    } catch (e) {
      if (e.status === 409) { if (afterClose) afterClose(); staleBanner(); } else toast('Couldn\u2019t discard: ' + e.message, true);
    }
  }

  async function close() {
    if (unsavedWork()) {
      const yes = await dialog('Your last change isn\u2019t saved yet. Close anyway?', { ok: 'Close', danger: true });
      if (!yes) return;
    }
    leave(API.url('closeUrl'));
  }

  /* ---------- Publish check ---------- */

  function chk(cls, mark, title, small, action) {
    return h('div', { class: 'chk ' + cls }, h('span', { class: 'bx' }, mark),
      h('span', { class: 'tx' }, title, small ? h('small', null, small) : null),
      action ? btn('pbtn', null, action[0], action[1]) : null);
  }
  const names = (list, key) => list.slice(0, 6).map((x) => x[key || 'label'] || x.name || x.entity_id).join(', ') + (list.length > 6 ? ` and ${list.length - 6} more` : '');

  async function publish() {
    if (window.BDHShell && BDHShell.stopDrags) BDHShell.stopDrags();
    if (S().dirty || saveState !== 'clean') { toast('Wait for the draft to save, then publish.', true); return; }
    // The sheet describes API.state.doc, the draft this window last saved, so
    // the check and Publish both name that revision. If another window has
    // saved since, the server answers 409 and nothing is published.
    const reviewed = API.state.revision;
    let c;
    try { c = await API.req(API.url('checkUrl') + '?revision=' + encodeURIComponent(reviewed)); } catch (e) {
      if (e.status === 409) { publishFailed(e); return; }
      toast('Couldn\u2019t check the plan: ' + e.message, true); return;
    }
    const doc = API.state.doc || { floors: [], devices: [], pins: [] };
    const st = (API.state && API.state.status) || {};
    const placed = new Set((doc.pins || []).map((p) => p.device));
    for (const o of doc.openings || []) if (o.device) placed.add(o.device);
    const indoor = doc.floors.filter((f) => f.kind !== 'outside').length;
    const outside = doc.floors.length - indoor;
    const floorsText = plural(indoor, 'floor') + (outside ? ' and Outside' : '');
    modal('Publish the floor plan?', (box, done) => {
      box.append(note('Guests on the wall screen and phones get this version straight away.'));
      box.append(chk('ok', '\u2713', floorsText + ' \u00b7 ' + plural(placed.size, 'device') + ' placed'));
      if (!c.ha_ok) box.append(chk('amb', '!', 'Home Assistant didn\u2019t answer, so links weren\u2019t checked'));
      for (const b of c.broken_links.slice(0, 4)) {
        box.append(chk('bad', '!', (b.label || b.entity_id) + ' is missing in Home Assistant', 'Guests see it greyed out as \u201cNot available\u201d.',
          ['Fix', () => { done(); if (window.BDHShell) BDHShell.showDevice(b.device_id); }]));
      }
      if (c.broken_links.length > 4) box.append(chk('bad', '!', plural(c.broken_links.length - 4, 'more device') + ' missing in Home Assistant'));
      if (c.losing_access.length) {
        box.append(chk('amb', '!', plural(c.losing_access.length, 'device') + ' guests can use today won\u2019t be reachable after publishing',
          names(c.losing_access, 'name') + '. Place them or add them to More controls.',
          ['Review', () => { done(); if (window.BDHShell) BDHShell.openAttention(); }]));
      }
      if (c.not_placed.length) {
        box.append(chk('amb', '!', (c.not_placed.length === 1 ? '1 linked device isn\u2019t' : c.not_placed.length + ' linked devices aren\u2019t') + ' on the plan or in More controls',
          names(c.not_placed) + '.', ['Review', () => { done(); if (window.BDHShell) BDHShell.openAttention(); }]));
      }
      for (const n of c.not_linked.slice(0, 3)) {
        box.append(chk('dim', '\u2013', (n.label || 'A device') + ' isn\u2019t linked yet', 'Guests won\u2019t see it until it\u2019s linked. That\u2019s fine.'));
      }
      if (c.not_linked.length > 3) box.append(chk('dim', '\u2013', plural(c.not_linked.length - 3, 'more device') + ' not linked yet', 'That\u2019s fine.'));
      const worry = c.broken_links.length || c.losing_access.length;
      const go = btn('pbtn pri', 'publish', worry ? 'Publish anyway' : 'Publish', async () => {
        go.disabled = true;
        try {
          const r = await API.req(API.url('publishUrl'), { method: 'POST', body: JSON.stringify({ draft_revision: reviewed }) });
          API.state.status = r.status;
          done();
          paintStatus();
          toast('Published. Guests see this version now.');
        } catch (e) {
          done();
          publishFailed(e);
        }
      });
      const row = h('div', { class: 'row' });
      if (st.published && st.unpublished_changes) row.append(btn('pbtn dng', 'trash', 'Discard draft', () => discard(done)));
      row.append(h('span', { class: 'grow' }), btn('pbtn', null, 'Back to editing', done), go);
      box.append(row);
      if (st.published && st.unpublished_changes) box.append(note('Discard draft goes back to the plan guests see now.'));
    }, { width: tablet() ? 720 : 780 });
  }

  function publishFailed(e) {
    if (e.status === 409) {
      modal('Couldn\u2019t publish', (box, done) => {
        box.append(chk('bad', '!', 'The draft changed after you opened the check, so nothing was published.',
          'Someone may be editing in another window. Reload to see the latest draft, then publish again.'));
        box.append(h('div', { class: 'row' }, h('span', { class: 'grow' }), btn('pbtn', null, 'Not now', done),
          btn('pbtn pri', 'reload', 'Reload', () => { leave(); })));
      }, { width: 640 });
      return;
    }
    if (e.status === 400 && e.body && e.body.errors) {
      modal('Couldn\u2019t publish', (box, done) => {
        for (const m of plainErrors(e.body.errors)) box.append(chk('bad', '!', m));
        box.append(h('div', { class: 'row' }, h('span', { class: 'grow' }), btn('pbtn pri', null, 'Back to editing', done)));
      }, { width: 640 });
      return;
    }
    toast('Couldn\u2019t publish: ' + e.message, true);
  }

  /* ---------- icon picker ---------- */

  function iconPicker(d) {
    const kind = d.kind || 'light';
    const dom = d.entity ? d.entity.split('.')[0] : null;
    /* A device on a switch (a relay) may be any kind switch.* can be: picking
     * a light icon makes it a light, a fan, heater or switch icon makes it
     * that (#55). Other devices keep their own kind's icons. */
    const mixed = dom === 'switch' && kind !== 'shade';
    const allowed = (g) => (KIND_DOMAINS[iconKind(g)] || []).includes(dom);
    const groups = mixed ? [['Lights', LIGHT_ICONS.filter(allowed)], ['Switch, fan or heater', OTHER_ICONS.filter(allowed)]]
      : [[null, kind === 'light' ? LIGHT_ICONS : OTHER_ICONS]];
    const kindOf = (g) => (mixed ? iconKind(g) : kind);
    /* Only what is on offer can be picked or kept: a relay given the Shade
     * icon by the old picker starts on its suggestion instead (#55). */
    const offered = groups.flatMap(([, pool]) => pool);
    const sug = offered.includes(suggestedIcon(d.entity, kind, d.name)) ? suggestedIcon(d.entity, kind, d.name) : offered[0];
    let pick = offered.includes(d.b.icon) ? d.b.icon : sug;
    const many = d.pins.length > 1;
    const m = modal('Icon for ' + (d.name || 'this device'), (box, done) => {
      box.append(note(many ? 'Every pin uses it, here and on the guest plan.' : 'Used here and on the guest plan.'));
      const grids = h('div', { class: 'icgroups' });
      const pv = h('div', { class: 'pvrow' });
      const use = btn('pbtn pri', 'check', '', null);
      const sqOf = (g) => (kindOf(g) !== 'light' ? ' sq' : '');
      const paint = () => {
        grids.replaceChildren(...groups.map(([title, pool]) => [title ? h('div', { class: 'sech' }, title) : null,
          h('div', { class: 'icgrid' }, pool.map((g) => h('button', { type: 'button', class: 'ict', 'aria-pressed': String(g === pick), onclick: () => { pick = g; paint(); } },
            g === sug ? h('span', { class: 'sug' }, 'Suggested') : null,
            h('span', { class: 'gi big' + sqOf(g), html: BDHPlanIcons.svg(g, '') }), ICON_NAME[g])))]).flat().filter(Boolean));
        const to = kindOf(pick);
        const where = d.b.counts_as === 'outside' ? 'outside' : (d.floor && d.floor.bdh && d.floor.bdh.kind) || 'indoor';
        const offBy = '\u201cTurn off ' + lc((d.floor && d.floor.name) || 'floor') + ' lights\u201d';
        const why = to !== kind ? (to === 'light'
          ? (BDHAdapter.defaultInFloorOff(to, pick, where) ? 'It becomes a light: a round pin, turned off by ' + offBy + '.'
            : 'It becomes a light: a round pin, left alone by the floor\u2019s Turn off button.')
          : 'It becomes ' + KIND_WORD[to] + ': a square pin, not turned off with the floor\u2019s lights.')
          : kind === 'light' && !mixed ? 'Shades, fans, heaters and switches have their own icons.' : null;
        pv.replaceChildren(h('span', null, 'Guests see'), h('span', { class: 'gi big' + sqOf(pick), html: BDHPlanIcons.svg(pick, '') }), h('span', null, 'off'),
          h('span', { class: 'gi big on' + sqOf(pick), html: BDHPlanIcons.svg(pick, '') }), h('span', null, 'on'),
          ...(why ? [h('span', { class: 'pvwhy' + (to !== kind ? ' chg' : '') }, why)] : []));
        use.innerHTML = ic('check') + esc('Use ' + ICON_NAME[pick].split(' /')[0]);
      };
      use.addEventListener('click', () => {
        if (!offered.includes(pick)) return;
        const to = kindOf(pick);
        if (to !== kind && !(KIND_DOMAINS[to] || []).includes(dom)) return;
        if (to !== kind) {
          // A new kind: the icon is kept as chosen (the suggestion is per
          // kind) and Floor off starts from the new kind's default.
          const where = d.b.counts_as === 'outside' ? 'outside' : (d.floor && d.floor.bdh && d.floor.bdh.kind) || 'indoor';
          setDevice(d.id, { kind: to, icon: pick, in_floor_off: BDHAdapter.defaultInFloorOff(to, pick, where) }, 'make it ' + KIND_WORD[to]);
        } else setDevice(d.id, { icon: pick }, 'choose icon');   // what was picked is kept, even the suggestion (#71)
        done();
      });
      paint();
      // The preview and buttons stay in view when the grid scrolls (#55);
      // a tile scrolled to (by keyboard or code) stops above them.
      const foot = h('div', { class: 'icfoot' }, pv, h('div', { class: 'row' },
        btn('pbtn', 'undo', 'Use suggested (' + ICON_NAME[sug].split(' /')[0] + ')', () => { setDevice(d.id, { icon: null }, 'suggested icon'); done(); }),
        h('span', { class: 'grow' }), btn('pbtn', null, 'Cancel', done), use));
      box.append(grids, foot);
      if (window.ResizeObserver) new ResizeObserver(() => padFoot(box)).observe(foot);
    }, { width: tablet() ? 680 : 760 });
    padFoot(m.box);
  }
  /* A tile scrolled to stops above the sticky preview and buttons. */
  function padFoot(box) {
    const foot = box && box.querySelector('.icfoot');
    if (foot) box.style.scrollPaddingBottom = foot.offsetHeight + 'px';
  }

  function iconRow(d) {
    const chosen = !!d.b.icon;
    const many = d.pins.length > 1;
    const sub = (chosen ? 'Chosen by you' : 'Suggested') + (many ? ' \u00b7 every pin uses it' : '');
    return [lbl('Icon'), h('button', { type: 'button', class: 'iconrow', onclick: () => iconPicker(d) },
      h('span', { class: 'gi' + (d.kind !== 'light' ? ' sq' : ''), html: BDHPlanIcons.svg(d.icon, '') }),
      h('span', { class: 'tx' }, ICON_NAME[d.icon] || d.icon, h('small', null, sub)), h('span', { class: 'chg' }, 'Change'))];
  }

  /* ---------- entity picker ---------- */

  const DOMAIN_KIND = { light: 'light', cover: 'shade', fan: 'fan' };
  function kindForEntity(e) {
    const dom = e.entity_id.split('.')[0];
    if (DOMAIN_KIND[dom]) return DOMAIN_KIND[dom];
    if (e.icon === 'fan') return 'fan';
    if (e.icon === 'heater') return 'heater';
    if (LIGHT_ICONS.includes(e.icon)) return 'light';
    return 'switch';
  }
  async function searchEntities(q) {
    if (!q) return S().entities || [];
    try {
      const r = await API.req(API.url('entitiesUrl') + '?q=' + encodeURIComponent(q));
      return r.entities || [];
    } catch (e) { return []; }
  }
  /* Pick an entity: filter is a list of domains, or null for any. */
  function entityPicker(title, domains, onpick) {
    modal(title, (box, done) => {
      const inp = h('input', { type: 'text', placeholder: 'Search name or entity', 'aria-label': 'Search' });
      const list = h('div', { class: 'list', style: 'max-height:50vh;overflow:auto' });
      let seq = 0;
      const paint = async () => {
        const my = ++seq;
        const q = inp.value.trim();
        let rows = await searchEntities(q);
        if (my !== seq) return;
        if (domains) rows = rows.filter((e) => domains.includes(e.entity_id.split('.')[0]));
        if (q && !rows.length) { list.replaceChildren(note('Nothing matches \u201c' + q + '\u201d.')); return; }
        list.replaceChildren(...rows.slice(0, 60).map((e) => devRow({ kind: kindForEntity(e), entity: e.entity_id, name: e.name, icon: e.icon || 'switch' },
          e.entity_id + (e.area ? ' \u00b7 ' + e.area : ''), e.bound ? h('span', { class: 'tag dim' }, 'On the plan') : null, '', () => { done(); rememberEntity(e); onpick(e); })));
      };
      let t = null;
      inp.addEventListener('input', () => { clearTimeout(t); t = setTimeout(paint, 200); });
      box.append(h('div', { class: 'xsearch', html: ic('search') }, inp), list,
        note(domains && domains.length === 1 && domains[0] === 'cover' ? 'Shades and screens from Home Assistant.' : 'Search to find switches and other devices.'));
      paint();
      setTimeout(() => inp.focus(), 0);
    }, { width: 640 });
  }

  /* ---------- properties panels ---------- */

  const WALL_NAME = { n: 'North', s: 'South', e: 'East', w: 'West' };
  const floorOf = (fid) => (S().project.floors || []).find((f) => f.id === fid);
  function fbdh(floor) { floor.bdh = floor.bdh || { kind: 'indoor', wall_screen: null, background: null }; return floor.bdh; }

  function head(box, title, cls) {
    const hd = h('div', { class: 'hd' + (cls ? ' ' + cls : ''), html: (cls === 'bad' ? ic('warn') : '') + esc(title) });
    if (tablet()) hd.append(btn('ib', 'x', '', () => { Store.select(null); if (window.BDHShell) BDHShell.closePanels(); }, { 'aria-label': 'Close' }));
    const bd = h('div', { class: 'bd' });
    box.append(hd, bd);
    return bd;
  }
  function nameField(value, onchange, label) {
    const inp = h('input', { type: 'text', value: value || '', 'aria-label': label || 'Name', maxlength: '60' });
    inp.addEventListener('change', () => onchange(inp.value.trim()));
    inp.addEventListener('keydown', (ev) => { ev.stopPropagation(); if (ev.key === 'Enter') inp.blur(); });
    return inp;
  }

  function countOn(floor) {
    const rooms = (floor.rooms || []).length;
    const devs = (floor.items || []).filter((i) => i.kind !== 'furniture').length;
    const furn = (floor.items || []).filter((i) => i.kind === 'furniture').length;
    const ops = (floor.openings || []).length;
    return { rooms, devs, furn, ops, things: rooms + devs + furn + ops };
  }

  function floorPanel(box, floor) {
    const fb = fbdh(floor);
    const bd = head(box, 'Floor');
    bd.append(lbl('Name'), nameField(floor.name, (v) => { if (v && v !== floor.name) Store.mutate(() => { floor.name = v; }, 'rename floor'); }, 'Floor name'));
    bd.append(lbl('This floor is'), seg([['indoor', 'Inside'], ['outside', 'Outside']], fb.kind || 'indoor',
      (v) => Store.mutate(() => { fbdh(floor).kind = v; }, 'floor kind'), 'Inside or outside'));
    bd.append(note(fb.kind === 'outside' ? 'Guests see it on its own Outside tab. Lights here are left alone by the floor\u2019s Turn off button.'
      : 'Guests see a tab for each floor, in the order on the Floors list.'));
    const c = countOn(floor);
    bd.append(note(c.things ? `${plural(c.rooms, 'room')} \u00b7 ${plural(c.ops, 'door or window', 'doors and windows')} \u00b7 ${plural(c.furn, 'piece', 'pieces')} of furniture \u00b7 ${plural(c.devs, 'device pin')}`
      : 'Nothing placed yet. Start with the rooms.'));
    bd.append(hr(), lbl('Trace over a picture (optional)'),
      btn('pbtn', 'picture', fb.background ? 'Trace photo settings' : 'Add a photo or plan', () => BDHShell.openTrace()),
      note('You don\u2019t need one. If you add one, it shows faintly under the grid while you draw. Guests never see it.'));
    bd.append(hr(), lbl('Wall screen'));
    if (fb.wall_screen) {
      bd.append(note('The wall screen shows \u201cYou are here\u201d at its marker. Drag the marker to move it.'),
        btn('pbtn', 'trash', 'Remove the wall screen marker', () => Store.mutate(() => { fbdh(floor).wall_screen = null; }, 'remove wall screen')));
    } else {
      bd.append(btn('pbtn', 'screen', 'Place the wall screen', () => BDHShell.placeWallScreen()),
        note('Only the wall screen shows it, as \u201cYou are here\u201d. Phones and browsers never do. One per floor.'));
    }
    bd.append(hr(), trow('Snap to grid', 'Corners land on the grid and line up with nearby walls', S().view.snap !== false,
      (on) => { S().view.snap = on; const t = $('snapToggle'); if (t) t.checked = on; Store.emit('view'); renderAgain(); }));
    if ((S().project.floors || []).length > 1) {
      bd.append(btn('pbtn dng', 'trash', 'Delete this floor', async () => {
        const what = c.things ? ` and the ${plural(c.things, 'thing')} on it` : '';
        if (!(await dialog(`Delete \u201c${floor.name}\u201d${what}? Undo brings it back.`, { ok: 'Delete floor', danger: true }))) return;
        Store.mutate((P) => { P.floors = P.floors.filter((f) => f !== floor); }, 'delete floor');
        S().activeFloorId = S().project.floors[0].id;
        Store.select(null);
        Store.emit('floor');
      }));
    }
  }

  function roomPanel(box, floor, room) {
    const bd = head(box, 'Room');
    bd.append(lbl('Name'), nameField(room.name, (v) => { if (v !== room.name) Store.mutate(() => { room.name = v || 'Room'; }, 'rename room'); }, 'Room name'));
    bd.append(seg([['in', 'Indoor'], ['out', 'Outdoor']], room.outdoor ? 'out' : 'in', (v) => Store.mutate(() => {
      room.outdoor = v === 'out';
      room.flooringOptions = Object.assign({}, room.flooringOptions, { color: room.outdoor ? '@floorOutdoor' : '@floorDefault' });
    }, 'room indoor or outdoor'), 'Indoor or outdoor'));
    room.bdh = room.bdh || {};
    const pts = BDHAdapter.fpsPoints(room);
    const edges = BDHAdapter.fpsEdges(pts);
    // Its size, so a plan can be drawn to an architect's numbers (#29).
    const size = roomSize(pts);
    if (size) bd.append(h('div', { class: 'lbl', 'data-room-size': '' }, (size.rect ? 'Size ' : 'Fits in ') + size.text));
    if (!Array.isArray(room.bdh.sides) || room.bdh.sides.length !== edges.length) { room.bdh.sides = edges.map(() => 'wall'); room.bdh.parts = null; }
    bd.append(hr());
    const letters = edges.map((e) => e.wall);
    const KINDS = [['wall', 'Wall'], ['open', 'Open'], ['half', 'Half wall']];
    edges.forEach((e, i) => {
      // An L-shaped room has two walls facing each way: their lengths tell
      // them apart (#27).
      const twin = e.wall && letters.filter((x) => x === e.wall).length > 1;
      const label = (WALL_NAME[e.wall] || 'Side ' + (i + 1)) + ' wall' +
        (twin ? ' \u00b7 ' + fmtFt(Math.hypot(e.b[0] - e.a[0], e.b[1] - e.a[1])) : '');
      const set = (from, to) => (k) => Store.mutate(() => BDHAdapter.setSideKind(floor, room, i, from, to, k), 'wall kind');
      // A side shared with more than one neighbour, or with one along only
      // part of it, is in pieces, each with its own kind (#34): the open
      // arch into the entry and the railing above the stairs.
      const pieces = BDHAdapter.sidePieces(floor, room, i);
      const withWho = (rs) => rs.length ? rs.map((x) => x.name).join(', ') : 'outside';
      if (pieces.length <= 1) {
        const shared = BDHAdapter.sharedSides(floor, room, i);
        const l = h('div', { class: 'lbl' }, label);
        if (shared.length) l.append(' \u00b7 shared with ', h('b', { style: 'color:var(--text);font-weight:normal' }, shared.map((s) => s.room.name).join(', ')));
        const p = pieces[0];
        bd.append(l, seg(KINDS, p ? p.kind : room.bdh.sides[i], set(-Infinity, Infinity), label));
        return;
      }
      bd.append(h('div', { class: 'lbl', 'data-side-pieces': String(pieces.length) }, label + ' \u00b7 in ' + pieces.length + ' parts'));
      for (const p of pieces) {
        const plabel = label + ', ' + fmtFt(p.len) + ' ' + (p.rooms.length ? 'with ' : '') + withWho(p.rooms);
        bd.append(h('div', { class: 'lbl sub', 'data-side-piece': '' }, fmtFt(p.len) + ' \u00b7 ', h('b', { style: 'color:var(--text);font-weight:normal' }, withWho(p.rooms))),
          seg(KINDS, p.kind, set(p.from, p.to), plabel));
      }
    });
    bd.append(note('A shared wall is a single wall. Change it here and the neighbouring room changes too.'));
    bd.append(hr(), btn('pbtn dng', 'trash', 'Delete room', () => Canvas.deleteSelected()));
  }

  const OPEN_KINDS = [['door', 'Door'], ['double', 'Double'], ['sliding', 'Sliding'], ['opening', 'Opening'], ['window', 'Window'], ['stairs', 'Stairs']];
  const opKind = (op) => (op.bdh && op.bdh.kind) || ({ door_double: 'double', door_sliding: 'sliding', opening: 'opening', window: 'window' }[op.type] || 'door');
  function fmtFt(ft) {
    const inch = Math.round(ft * 12);
    const f = Math.floor(inch / 12), i = inch % 12;
    return f + ' ft' + (i ? ' ' + i + ' in' : '');
  }
  /* A room's width x depth and floor area. `rect` is false for any other
   * shape, whose width x depth is the box it fits in. */
  function roomSize(pts) {
    if (!pts || pts.length < 3) return null;
    const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
    const w = Math.max(...xs) - Math.min(...xs), d = Math.max(...ys) - Math.min(...ys);
    let a = 0;
    for (let i = 0; i < pts.length; i++) { const p = pts[i], q = pts[(i + 1) % pts.length]; a += p[0] * q[1] - q[0] * p[1]; }
    a = Math.abs(a) / 2;
    const rect = Math.abs(a - w * d) < 0.01;
    return { w, d, area: a, rect, text: fmtFt(w) + ' \u00d7 ' + fmtFt(d) + ' \u00b7 ' + Math.round(a) + ' sq ft' };
  }
  function openingRoom(floor, op) { return (floor.rooms || []).find((r) => r.id === op.room) || null; }
  /* Outdoors: an outside floor, an outdoor room, or (on a floor with rooms)
   * past every room's walls, like a porch light by the front door (#36). */
  function outsideAt(floor, room) {
    if (!floor) return false;
    if (fbdh(floor).kind === 'outside') return true;
    return room ? !!room.outdoor : (floor.rooms || []).length > 0;
  }
  function otherSide(floor, op) {
    const r = openingRoom(floor, op);
    return r ? BDHAdapter.facingRoom(floor, r, op) : null;
  }

  function openingPanel(box, floor, op) {
    const k = opKind(op);
    const title = k === 'window' ? 'Window' : k === 'stairs' ? 'Stairs' : k === 'opening' ? 'Opening' : 'Door';
    const bd = head(box, title);
    const r = openingRoom(floor, op), other = otherSide(floor, op);
    const edges = r ? BDHAdapter.fpsEdges(BDHAdapter.fpsPoints(r)) : [];
    const e = edges[Number.isInteger(op.edge) ? op.edge : edges.findIndex((x) => x.wall === op.wall)];
    bd.append(lbl('Where'), h('div', { class: 'fld' }, (r ? r.name : 'Room') + ' \u00b7 ' + lc((e && WALL_NAME[e.wall]) || 'angled') + ' wall' + (other ? ' (' + other.name + ')' : '')));
    const setKind = (nk) => Store.mutate(() => {
      // The stretch of wall the opening is on now, before the type widens
      // it (reviewer on #32): resolved after, a wider door's centre could
      // fall past the join and it moved to the next room's stretch. It
      // keeps its centre and stays on this stretch, narrower if it must.
      const span = wallSpan(floor, op);
      const c = (op.at || 0) + (op.w || 3) / 2;
      op.type = BDHAdapter.OPEN_TO_FPS[nk];
      op.bdh = Object.assign({}, op.bdh, { kind: nk });
      if (nk !== 'window' && nk !== 'opening' && nk !== 'stairs') { op.swing = op.swing || 'in'; op.hinge = op.hinge || 'start'; }
      let w = op.w || 3;
      if (nk === 'double' && w < 4) w = 5;
      if (nk === 'stairs' && w < 3) w = 3;
      if (w > span.len) w = Math.max(1, Math.floor(span.len * 12 + 1e-6) / 12);
      op.w = w;
      op.at = Math.max(span.lo, Math.min(span.hi - w, c - w / 2));
    }, 'opening type');
    bd.append(lbl('Type'), seg(OPEN_KINDS.slice(0, 3), k, setKind, 'Door type'), seg(OPEN_KINDS.slice(3), k, setKind, 'Opening type'));
    const hint = note('', 'wnote');
    hint.hidden = true;
    hint.setAttribute('role', 'status');
    bd.append(lbl('Width'), h('div', { class: 'row' },
      btn('ib', 'minus', '', () => widen(op, -1), { 'aria-label': 'Narrower' }),
      widthField(op, hint),
      btn('ib', 'plus', '', () => widen(op, 1), { 'aria-label': 'Wider' })), hint);
    const presets = (WIDTH_PRESETS[k] || []).filter((i) => i / 12 <= wallSpan(floor, op).len + 1e-6);
    if (presets.length) {
      const cur = Math.round((op.w || 3) * 12);
      bd.append(seg(presets.map((i) => [i, fmtIn(i)]), presets.includes(cur) ? cur : null, (i) => setWidth(op, i / 12), 'Common widths'));
    }
    if (k === 'door' || k === 'double' || k === 'sliding') {
      bd.append(lbl('Opens into'), seg([['in', r ? r.name : 'This room'], ['out', other ? other.name : 'Outside']], op.swing === 'out' ? 'out' : 'in',
        (v) => Store.mutate(() => { op.swing = v; }, 'door swing'), 'Opens into'));
      if (k !== 'double') {
        bd.append(lbl('Hinge side'), seg([['start', 'Left'], ['end', 'Right']], op.hinge === 'end' ? 'end' : 'start',
          (v) => Store.mutate(() => { op.hinge = v; }, 'door hinge'), 'Hinge side'));
      }
      bd.append(note('The two Flip buttons above the door do the same thing directly on the plan.'));
    }
    if (k === 'window' || k === 'door' || k === 'sliding' || k === 'double') shadeBlock(bd, floor, op);
    bd.append(hr(), btn('pbtn dng', 'trash', 'Delete ' + lc(title), () => Canvas.deleteSelected()));
  }
  /* Door and window widths (#32): typed in feet and inches (or cm), common
   * sizes one tap away, and Narrower/Wider step from one common size to the
   * next instead of by half a foot. Widths are whole inches. */
  const WIDTH_PRESETS = { door: [28, 30, 32, 36], double: [60, 72], sliding: [60, 72, 96], window: [24, 36, 48, 60, 72],
    opening: [36, 48, 72], stairs: [36, 42, 48] };
  const WIDTH_STEPS = [12, 18, 24, 28, 30, 32, 34, 36, 42, 48, 54, 60, 72, 84, 96, 108, 120, 144, 168, 192, 216, 240];
  const fmtIn = (i) => (i >= 12 ? Math.floor(i / 12) + '\u2032' : '') + (i % 12 || i < 12 ? (i % 12) + '\u2033' : '');
  /* "2'8\"", "2' 8", "32\"", "32 in", "2.5 ft", "3", "81 cm", "0.8 m" -> feet.
   * A bare number up to 20 is feet, above that inches. */
  function parseWidth(text) {
    const s = String(text || '').trim().toLowerCase().replace(/[\u2032\u2019]/g, "'").replace(/[\u2033\u201d]/g, '"').replace(/,/g, '.');
    if (!s) return null;
    let m = s.match(/^(\d+(?:\.\d+)?)\s*(cm|m|mm)$/);
    if (m) return Number(m[1]) * { cm: 1 / 30.48, m: 100 / 30.48, mm: 1 / 304.8 }[m[2]];
    m = s.match(/^(?:(\d+(?:\.\d+)?)\s*(?:'|ft|feet|foot))?\s*(?:(\d+(?:\.\d+)?)\s*(?:"|in|inch|inches)?)?$/);
    if (!m || (m[1] == null && m[2] == null)) return null;
    if (m[1] != null) return Number(m[1]) + (m[2] != null ? Number(m[2]) / 12 : 0);
    const n = Number(m[2]);
    return /("|in)/.test(s) || n > 20 ? n / 12 : n;
  }
  /* The stretch of wall an opening can use: `lo`..`hi` in the units of
   * op.at (x or y for a square-on wall, distance from the start for an
   * angled one), and its length. Not the whole side: the piece between
   * the corners (any room's) either side of the opening's centre, which
   * is the wall a save puts it on, so any width allowed here saves. */
  function wallSpan(floor, op) {
    const r = openingRoom(floor, op);
    const s = r ? BDHAdapter.openingSpan(floor, r, op) : null;
    return s || { lo: -Infinity, hi: Infinity, len: Infinity };
  }
  /* A new width, kept centred where it was and inside its wall. */
  function setWidth(op, ft) {
    const floor = Store.floor();
    const span = wallSpan(floor, op);
    const w = Math.max(1, Math.min(20, Math.floor(span.len * 12 + 1e-6) / 12, Math.round(ft * 12) / 12));
    const was = op.w || 3;
    if (!(w > 0) || Math.abs(w - was) < 1e-6) { Store.emit('selection'); return; }
    const at = Math.max(span.lo, Math.min(span.hi - w, (op.at || 0) - (w - was) / 2));
    Store.mutate(() => { op.at = Math.round(at * 10000) / 10000; op.w = Math.round(w * 10000) / 10000; }, w > was ? 'wider' : 'narrower');
  }
  function widen(op, by) {
    const cur = Math.round((op.w || 3) * 12);
    const next = by > 0 ? WIDTH_STEPS.find((i) => i > cur) : [...WIDTH_STEPS].reverse().find((i) => i < cur);
    if (next) setWidth(op, next / 12);
  }
  function widthField(op, hint) {
    const inp = h('input', { type: 'text', value: fmtFt(op.w || 3), 'aria-label': 'Width', inputmode: 'text', autocomplete: 'off',
      style: 'flex:1;min-width:0;text-align:center', title: 'Type a width: 2\u2032 8\u2033, 32 in, 3 ft or 81 cm' });
    const apply = () => {
      const ft = parseWidth(inp.value);
      // Not understood (UX): no error toast; the width stays, and the line
      // under the field says so and shows what it takes.
      if (ft == null || !(ft > 0)) {
        inp.value = fmtFt(op.w || 3);
        if (hint) { hint.textContent = 'Kept ' + fmtFt(op.w || 3) + '. Try 2\u2032 8\u2033, 32 in or 81 cm.'; hint.hidden = false; }
        return;
      }
      if (hint) hint.hidden = true;
      setWidth(op, ft);
    };
    inp.addEventListener('change', apply);
    inp.addEventListener('keydown', (ev) => { ev.stopPropagation(); if (ev.key === 'Enter') inp.blur(); if (ev.key === 'Escape') { inp.value = fmtFt(op.w || 3); inp.blur(); } });
    return inp;
  }
  function shadeBlock(bd, floor, op) {
    const sh = op.bdh && op.bdh.shade;
    bd.append(hr(), lbl('Shade'));
    if (!sh || !sh.entity_id) {
      bd.append(h('div', { class: 'row' }, h('span', { class: 'note', style: 'flex:1' }, 'No shade'),
        btn('pbtn sm', 'plus', 'Add', () => entityPicker('Shade for this ' + (opKind(op) === 'window' ? 'window' : 'door'), ['cover'], (e) => bindShade(op, e)))));
      return;
    }
    const st = deviceStatus(sh.entity_id);
    const d = { kind: 'shade', entity: sh.entity_id, name: sh.label || sh.entity_id, icon: 'shade', status: st };
    bd.append(devRow(d, st === 'missing' ? 'Missing in Home Assistant' : sh.entity_id,
      st === 'missing' ? h('span', { class: 'tag amb' }, 'Lost') : h('span', { class: 'tag ok', html: ic('link') + 'Linked' })));
    if (st === 'missing') bd.append(h('div', { class: 'badbox' }, 'Home Assistant no longer has ', h('b', null, sh.entity_id), '. Choose its new entity, or remove the shade.'));
    bd.append(h('div', { class: 'row' },
      btn('pbtn', 'link', 'Change', () => entityPicker('Shade for this ' + (opKind(op) === 'window' ? 'window' : 'door'), ['cover'], (e) => bindShade(op, e)), { style: 'flex:1;min-width:0' }),
      btn('pbtn', 'unlink', 'Remove', () => Store.mutate(() => { op.bdh.shade = null; }, 'remove shade'), { style: 'flex:1;min-width:0', 'aria-label': 'Remove shade' })));
    bd.append(lbl('Counts as'), seg([['inside', 'Inside'], ['outside', 'Outside']], sh.counts_as === 'outside' ? 'outside' : 'inside',
      (v) => Store.mutate(() => setShade(sh, 'counts_as', v), 'counts as'), 'Shade counts as'));
    bd.append(trow('Also list in More controls', 'For guests, beside the plan', !!sh.in_more_controls,
      (on) => Store.mutate(() => setShade(sh, 'in_more_controls', on), 'more controls')));
    // Dragged off the window (#67): one tap puts the button back on it.
    if (shadeMoved(sh)) {
      bd.append(h('div', { class: 'row' }, btn('pbtn', 'undo', 'Put back on window',
        () => Store.mutate(() => { delete sh.at; }, 'put shade back'), { style: 'flex:1;min-width:0', 'data-shade-back': '1' })));
    }
  }
  /* One shade over two windows is one device: a setting changed on one
   * window is the shade's, so every window's copy takes it. Changing only
   * the selected window's copy let the next save (of anything) take the
   * other window's unchanged copy back. */
  function setShade(sh, key, value) {
    for (const f of S().project.floors || []) {
      for (const o of f.openings || []) {
        const s = o.bdh && o.bdh.shade;
        if (s && s !== sh && sh.device && s.device === sh.device) s[key] = value;
      }
    }
    sh[key] = value;
  }
  function bindShade(op, e) {
    Store.mutate(() => {
      op.bdh = op.bdh || { kind: opKind(op) };
      const was = op.bdh.shade || {};
      const here = (S().project.floors || []).find((f) => (f.openings || []).includes(op));
      // A shade on an outdoor room's window (a deck screen) counts as
      // outside, like a light pinned in that room (#36).
      const outside = here ? outsideAt(here, openingRoom(here, op)) : false;
      op.bdh.shade = { device: was.device || newDeviceId(), entity_id: e.entity_id, label: e.name || e.entity_id, icon: was.icon == null ? null : was.icon,
        hidden: false, in_more_controls: !!was.in_more_controls, counts_as: was.counts_as || (outside ? 'outside' : 'inside'), in_floor_off: false,
        floor: was.floor || (here && here.id) || null };
      if (shadeMoved(was)) op.bdh.shade.at = was.at.slice();   // a new entity keeps the button where it was
    }, 'bind shade');
  }

  const FURN_NAME = { sofa: 'Sofa', armchair: 'Armchair', coffee_table: 'Coffee table', rug: 'Rug', dining_table: 'Dining table', island: 'Island',
    counter: 'Counter', bed: 'Bed', desk: 'Desk', wc: 'Toilet', basin: 'Vanity', washer_unit: 'Washer, dryer', fire_pit: 'Fireplace', fireplace: 'Fireplace', bbq: 'BBQ',
    pool: 'Hot tub', car: 'Car' };
  function furniturePanel(box, floor, it) {
    const bd = head(box, 'Furniture');
    const p = it.props = it.props || {};
    const room = PlanScene.roomAt(floor, it.at[0] + (p.w || 0) / 2, it.at[1] + (p.h || 0) / 2);
    bd.append(lbl('Item'), h('div', { class: 'fld' }, FURN_NAME[it.type] || (S().library.types['furniture.' + it.type] || {}).label || it.type,
      room ? h('small', null, room.name) : null));
    const size = (key, by) => Store.mutate(() => {
      const v = Math.max(1, Math.min(40, (Number(p[key]) || 3) + by));
      const d = v - (Number(p[key]) || 3);
      p[key] = v;
      if (key === 'w') it.at = [it.at[0] - d / 2, it.at[1]]; else it.at = [it.at[0], it.at[1] - d / 2];
    }, 'resize');
    const sizeRow = (key, name) => h('div', { class: 'row' }, btn('ib', 'minus', '', () => size(key, -0.5), { 'aria-label': name + ' smaller' }),
      h('div', { class: 'fld', style: 'flex:1;justify-content:center' }, name + ' ' + fmtFt(Number(p[key]) || 3)),
      btn('ib', 'plus', '', () => size(key, 0.5), { 'aria-label': name + ' bigger' }));
    bd.append(lbl('Size'), sizeRow('w', 'W'), sizeRow('h', 'D'));
    const rot = (((Math.round(Number(p.rot) || 0)) % 360) + 360) % 360;
    const opts = [0, 90, 180, 270].map((a) => [a, a + '\u00b0']);
    if (rot % 90) opts.unshift([rot, rot + '\u00b0']);
    bd.append(lbl('Turn'), seg(opts, rot, (a) => Store.mutate(() => { p.rot = a; }, 'turn'), 'Turn'));
    bd.append(note('Or drag the round handle: it turns freely and snaps every 15\u00b0. Drag a corner to resize.'));
    p.bdh = p.bdh || {};
    bd.append(trow('Mirror', 'Flip it left to right', !!p.bdh.mirror, (on) => Store.mutate(() => { p.bdh = Object.assign({}, p.bdh, { mirror: on }); }, 'mirror')));
    bd.append(hr(), h('div', { class: 'row' }, btn('pbtn', 'copy', 'Duplicate', () => Canvas.duplicateSelected(), { style: 'flex:1' }),
      btn('pbtn dng', 'trash', 'Delete', () => Canvas.deleteSelected(), { style: 'flex:1' })));
  }

  function floorOffTitle(floor) {
    return 'Turned off by \u201cTurn off ' + lc((floor && floor.name) || 'floor') + ' lights\u201d';
  }

  function devicePanel(box, floor, d) {
    if (d.status === 'missing') return brokenPanel(box, floor, d);
    const bd = head(box, 'Device');
    const tag = !d.entity ? h('span', { class: 'tag dim' }, 'Not linked')
      : d.status === 'unavailable' ? h('span', { class: 'tag amb' }, 'Not responding') : h('span', { class: 'tag ok', html: ic('link') + 'Linked' });
    bd.append(devRow(d, d.entity ? null : 'Not linked to Home Assistant', tag));
    if (d.entity) bd.append(h('div', { class: 'entid' }, d.entity));
    if (d.status === 'unavailable') bd.append(note('It exists in Home Assistant but isn\u2019t responding right now. Guests see \u201cNot responding right now\u201d; it recovers by itself.'));
    const pins = d.pins.length;
    bd.append(h('div', { class: 'row' }, h('span', { class: 'tag acc' }, plural(pins, 'pin') + (pins > 1 ? ' \u00b7 same ' + (d.kind === 'light' ? 'light' : 'device') : '')),
      btn('chipb', 'plus', 'Add pin', () => BDHShell.addPin(d), { style: 'margin-left:auto' })));
    if (pins > 1) bd.append(note('Every pin controls the same Home Assistant ' + (d.kind === 'light' ? 'light' : 'device') + '. Guests can tap any of them.', 'tabhide'));
    bd.append(...iconRow(d), hr());
    bd.append(lbl('Counts as'), seg([['inside', 'Inside'], ['outside', 'Outside']], d.b.counts_as || 'inside',
      (v) => setDevice(d.id, { counts_as: v }, 'counts as'), 'Counts as'));
    if (d.kind === 'light') {
      bd.append(trow(floorOffTitle(d.floor), d.b.in_floor_off ? null : 'It\u2019s drawn on this floor, but that button leaves it alone.', !!d.b.in_floor_off,
        (on) => setDevice(d.id, { in_floor_off: on }, 'floor off')));
    }
    bd.append(trow('Also list in More controls', 'For guests, beside the plan', !!d.b.in_more_controls, (on) => setDevice(d.id, { in_more_controls: on }, 'more controls'), !!d.b.hidden));
    bd.append(hr(), h('div', { class: 'row' },
      btn('pbtn', 'link', d.entity ? 'Change entity' : 'Link entity', () => pickFor(d), { style: 'flex:1' }),
      btn('pbtn', d.b.hidden ? 'eye' : 'eyeoff', d.b.hidden ? 'Unhide' : 'Hide', () => setDevice(d.id, { hidden: !d.b.hidden }, d.b.hidden ? 'unhide' : 'hide'), { style: 'flex:1' })));
    if (d.b.hidden) bd.append(note('Hidden devices never show to guests, on the plan or in More controls.'));
    bd.append(btn('pbtn dng', 'trash', 'Remove from plan', () => removeDevice(d.id, false)));
  }
  function pickFor(d) {
    const doms = d.kind === 'shade' ? ['cover'] : d.kind === 'light' ? ['light', 'switch'] : d.kind === 'fan' ? ['fan', 'switch'] : ['switch'];
    entityPicker('Entity for ' + (d.name || 'this device'), doms, (e) => setDevice(d.id, { entity: e.entity_id, name: d.entity ? d.name : (e.name || e.entity_id) }, 'link entity'));
  }

  function brokenPanel(box, floor, d) {
    const bd = head(box, 'Broken link', 'bad');
    bd.append(devRow(d, d.entity));
    bd.append(h('div', { class: 'badbox' }, 'Home Assistant no longer has ', h('b', null, d.entity),
      '. It may have been renamed or removed. The pin stays where it is and is never linked to anything else unless you choose.'));
    bd.append(note('Guests see the pin greyed out with \u201cNot available\u201d.'));
    bd.append(btn('pbtn pri', 'link', 'Choose an entity', () => pickFor(d)));
    bd.append(h('div', { class: 'row' },
      btn('pbtn', 'unlink', 'Unlink', () => setDevice(d.id, { entity: null }, 'unlink'), { style: 'flex:1' }),
      btn('pbtn dng', 'trash', 'Remove', () => removeDevice(d.id, false), { style: 'flex:1' })));
    bd.append(hr(), note('Missing (red !) means Home Assistant no longer has it. Not responding (amber) means it exists but is offline right now; it recovers by itself.'));
  }

  /* While a device is being placed: what it is and how it will count. */
  function placingPanel(box, floor, pend) {
    const bd = head(box, 'Placing');
    const d = { kind: pend.kind, entity: pend.entity, name: pend.name, icon: pend.icon || suggestedIcon(pend.entity, pend.kind, pend.name), b: pend, pins: [] };
    bd.append(devRow(d, pend.entity));
    bd.append(note(pend.addPin ? 'Tap the plan where the extra pin goes. It controls the same device.'
      : 'Tap the plan where the ' + (pend.kind === 'light' ? 'light' : 'device') + ' is. Tap again to add a second pin for the same ' + (pend.kind === 'light' ? 'light' : 'device') + ' (for example, one per sconce).'));
    if (!pend.addPin) {
      bd.append(lbl('Icon'), h('div', { class: 'iconrow', style: 'cursor:default' },
        h('span', { class: 'gi' + (d.kind !== 'light' ? ' sq' : ''), html: BDHPlanIcons.svg(d.icon, '') }),
        h('span', { class: 'tx' }, ICON_NAME[d.icon] || d.icon, h('small', null, 'Suggested from the name. Change it after placing.'))));
      bd.append(note('Inside or outside, and whether the floor\u2019s Turn off button includes it, are set from the room you place it in. Change them after placing.'));
    }
    bd.append(btn('pbtn', null, 'Done', () => BDHShell.stopPlacing()));
  }
  function shadePanel(box, floor, pend) {
    const bd = head(box, 'Shade');
    bd.append(devRow({ kind: 'shade', entity: pend.entity, name: pend.name, icon: 'shade' }, pend.entity));
    bd.append(lbl('Window'), h('div', { class: 'fld', html: ic('window') + '<span>Tap a window on the plan</span>' }));
    bd.append(note('The shade\u2019s button sits in the middle of its window, so guests can tell which shade it is.'));
    bd.append(hr(), note('Shades and screens never count as lights and are never moved by the floor Off button.'));
    bd.append(btn('pbtn', null, 'Cancel', () => BDHShell.stopPlacing()));
  }

  /* The panel for what's selected; true when handled. */
  function inspector(box, floor) {
    box.replaceChildren();
    const sh = window.BDHShell;
    if (sh && sh.mode() === 'trace') { sh.tracePanel(box, floor); return true; }
    const pend = sh && sh.pending();
    if (pend && pend.shade) { shadePanel(box, floor, pend); return true; }
    if (pend && S().tool === 'place') { placingPanel(box, floor, pend); return true; }
    if (S().multi && S().multi.length > 1) {
      const bd = head(box, plural(S().multi.length, 'thing') + ' selected');
      bd.append(note('Drag any of them to move them together.'),
        h('div', { class: 'row' }, btn('pbtn', 'copy', 'Duplicate', () => Canvas.duplicateSelected(), { style: 'flex:1' }),
          btn('pbtn dng', 'trash', 'Delete', () => Canvas.deleteSelected(), { style: 'flex:1' })));
      return true;
    }
    const sel = S().selection && Store.selected();
    if (!sel) { floorPanel(box, floor); return true; }
    const k = S().selection.kind;
    if (k === 'room') { roomPanel(box, floor, sel); return true; }
    if (k === 'opening') { openingPanel(box, floor, sel); return true; }
    if (k === 'item') {
      if (sel.kind === 'furniture') { furniturePanel(box, floor, sel); return true; }
      const b = (sel.props && sel.props.bdh) || {};
      const d = allDevices().find((x) => x.id === (b.device || 'item:' + sel.id));
      if (d) { devicePanel(box, floor, d); return true; }
    }
    floorPanel(box, floor);
    return true;
  }
  function renderAgain() { if (window.Panels) Panels.renderInspector(); }

  /* ---------- plan-scene hooks ---------- */

  function pinRadius() { return tablet() ? 22 : 25; }

  /* A device pin: the guest view's round (light) or square (other) button
   * with the device's icon, plus its state marks. Sizes are screen pixels,
   * so they're divided by the zoom. */
  function pinNodes(item, P, zoom) {
    const b = (item.props && item.props.bdh) || {};
    const sel = S().selection;
    const selItem = sel && sel.kind === 'item' ? (S().project.floors || []).flatMap((f) => f.items || []).find((x) => x.id === sel.id) : null;
    const selDev = selItem && selItem.props && selItem.props.bdh && selItem.props.bdh.device;
    const isSel = selItem && (selItem.id === item.id || (selDev && selDev === b.device));
    const fade = selItem && !isSel && selItem.kind !== 'furniture';
    return deviceNodes({ b, kind: b.kind || kindOfItem(item), entity: item.entity, name: item.name || item.entity, at: item.at, isSel, fade, countPins: true }, P, zoom);
  }

  /* Where the editor draws a shade bound to a window or door (op.bdh.shade,
   * a device with no pin): the middle of the opening, in feet, or that plus
   * the offset the admin dragged it to (sh.at, #67). The guest view
   * (plan-view.js shadeSpots) puts it at the same point, the opening's
   * offset on its wall plus shade_offset; a shade over several windows is
   * drawn on each. `mid` is the window's middle, for the leader line. */
  function openingShadeSpots(floor) {
    const out = [];
    for (const op of (floor && floor.openings) || []) {
      const sh = op.bdh && op.bdh.shade;
      if (!sh || !sh.entity_id) continue;
      const room = (floor.rooms || []).find((r) => r.id === op.room);
      const edge = room && PlanScene.openingEdgeOf(room, op);
      if (!edge) continue;
      const w = Number(op.w) || 2.5;
      const mid = PlanScene.pointOn(edge, (Number(op.at) || 0) + w / 2);
      const off = shadeMoved(sh) ? sh.at : [0, 0];
      out.push({ op, sh, mid, moved: shadeMoved(sh), at: [mid[0] + Number(off[0]), mid[1] + Number(off[1])] });
    }
    return out;
  }
  /* Has the shade's button been moved off its window? Less than half an
   * inch is "on the window": the server keeps whole inches. */
  function shadeMoved(sh) {
    return !!(sh && Array.isArray(sh.at) && (Math.abs(Number(sh.at[0]) || 0) >= 1 / 24 || Math.abs(Number(sh.at[1]) || 0) >= 1 / 24));
  }

  /* The shade's button on its window, drawn like a pin of the same shade.
   * Moved off the window, a thin line joins it to the window's middle. */
  function openingShadeNodes(floor, P, zoom) {
    const sel = S().selection;
    const selItem = sel && sel.kind === 'item' ? (S().project.floors || []).flatMap((f) => f.items || []).find((x) => x.id === sel.id) : null;
    const selDev = selItem && selItem.props && selItem.props.bdh && selItem.props.bdh.device;
    const out = [];
    const F = (px) => px / (zoom || 1);
    for (const { op, sh, at, mid, moved } of openingShadeSpots(floor)) {
      const isSel = (sel && sel.kind === 'opening' && sel.id === op.id) || (!!selDev && selDev === sh.device);
      const fade = selItem && !isSel && selItem.kind !== 'furniture';
      if (moved) {
        out.push({ tag: 'line', attrs: { x1: P.X(mid[0]), y1: P.Y(mid[1]), x2: P.X(at[0]), y2: P.Y(at[1]),
          stroke: '#a0bee6', 'stroke-width': F(1.5), 'stroke-linecap': 'round', opacity: fade ? 0.25 : 0.5,
          'pointer-events': 'none', 'data-bdh-leader': String(op.id) } });
      }
      out.push(...deviceNodes({ b: sh, kind: 'shade', entity: sh.entity_id, name: sh.label || sh.entity_id, at, isSel, fade, opening: op.id }, P, zoom));
    }
    return out;
  }

  /* One device's button: a pin, or a shade on its window. */
  function deviceNodes(o, P, zoom) {
    const z = zoom || 1;
    const F = (px) => px / z;
    const b = o.b || {};
    const kind = o.kind;
    const icon = shownIcon(Object.assign({ kind }, b), o.entity, o.name);
    const st = deviceStatus(o.entity);
    const isSel = o.isSel, fade = o.fade;
    const x = P.X(o.at[0]), y = P.Y(o.at[1]);
    const r = F(pinRadius()), sq = kind !== 'light';
    const kids = [];
    if (isSel) {
      kids.push(sq ? { tag: 'rect', attrs: { x: x - r - F(7), y: y - r - F(7), width: 2 * r + F(14), height: 2 * r + F(14), rx: F(18), fill: 'none', stroke: '#fff', 'stroke-width': F(3) } }
        : { tag: 'circle', attrs: { cx: x, cy: y, r: r + F(7), fill: 'none', stroke: '#fff', 'stroke-width': F(3) } });
    }
    const stroke = st === 'missing' ? '#ff6b6b' : st === 'unavailable' ? '#ffb44a' : '#6b7c96';
    const body = { fill: '#121925', stroke, 'stroke-width': F(2.5) };
    if (!o.entity) body['stroke-dasharray'] = F(5) + ' ' + F(4);
    kids.push(sq ? { tag: 'rect', attrs: Object.assign({ x: x - r, y: y - r, width: 2 * r, height: 2 * r, rx: F(12) }, body) }
      : { tag: 'circle', attrs: Object.assign({ cx: x, cy: y, r }, body) });
    const s = (r * 1.2) / 24;
    kids.push({ tag: 'g', attrs: { transform: `translate(${x - r * 0.6} ${y - r * 0.6}) scale(${s})`, fill: 'none',
      stroke: st === 'missing' ? '#ff9b9b' : st === 'unavailable' ? '#ffc46b' : '#cfd8e6', 'stroke-width': 2.2, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' },
      children: BDHPlanIcons.nodes(icon).map((n) => ({ tag: n.tag, attrs: Object.assign({}, n.attrs) })) });
    if (b.counts_as === 'outside') kids.push({ tag: 'circle', attrs: { cx: x + r * 0.72, cy: y + r * 0.72, r: F(6), fill: '#5fd0c0', stroke: '#0b1018', 'stroke-width': F(2) } });
    const badge = (fill, ink, text) => {
      kids.push({ tag: 'circle', attrs: { cx: x + r * 0.75, cy: y - r * 0.75, r: F(10), fill, stroke: '#0b1018', 'stroke-width': F(2) } });
      kids.push({ tag: 'text', attrs: { x: x + r * 0.75, y: y - r * 0.75 + F(5.5), 'text-anchor': 'middle', 'font-size': F(15), 'font-weight': 'bold', fill: ink, 'font-family': 'Arial' }, text });
    };
    if (st === 'missing') badge('#ff6b6b', '#2a0d0d', '!');
    else if (st === 'unavailable') badge('#ffb44a', '#2a1a04', '?');
    else if (o.countPins && isSel && b.device) {
      const n = (S().project.floors || []).reduce((a, f) => a + (f.items || []).filter((i) => i.props && i.props.bdh && i.props.bdh.device === b.device).length, 0);
      if (n > 1) {
        const bx = x + r * 0.85, by = y - r * 0.85;
        kids.push({ tag: 'rect', attrs: { x: bx - F(14), y: by - F(11), width: F(28), height: F(22), rx: F(11), fill: '#16253a', stroke: '#7cc4ff', 'stroke-width': F(1.5) } });
        kids.push({ tag: 'text', attrs: { x: bx, y: by + F(5), 'text-anchor': 'middle', 'font-size': F(14), fill: '#7cc4ff', 'font-family': 'Arial' }, text: '\u00d7' + n });
      }
    }
    // What is drawn where, for the editor/guest view drift test: the device,
    // its icon and the spot in plan inches (the guest view's units).
    const attrs = { opacity: b.hidden ? 0.45 : fade ? 0.55 : 1, 'data-bdh-icon': icon,
      'data-bdh-at': Math.round(o.at[0] * 12) + ',' + Math.round(o.at[1] * 12) };
    if (b.device) attrs['data-bdh-device'] = b.device;
    if (o.opening) attrs['data-bdh-opening'] = String(o.opening);
    return [{ tag: 'g', attrs, children: kids }];
  }

  /* The trace photo, under everything, only while editing. */
  function backdropNodes(floor, P) {
    const bg = floor && floor.bdh && floor.bdh.background;
    if (!bg || !bg.media_id || bg.visible === false) return [];
    const x = P.X(bg.x), y = P.Y(bg.y), w = P.S(bg.w), hh = P.S(bg.h);
    const attrs = { href: API.url('mediaUrl') + bg.media_id + '/', x, y, width: w, height: hh, preserveAspectRatio: 'none',
      opacity: bg.opacity == null ? 0.35 : bg.opacity, 'pointer-events': 'none', 'data-bdh-trace': '1' };
    if (bg.rotation) attrs.transform = `rotate(${bg.rotation} ${x + w / 2} ${y + hh / 2})`;
    return [{ tag: 'image', attrs }];
  }

  /* The wall-screen marker, and the trace photo's frame while adjusting it. */
  function overlayNodes(floor, P, zoom) {
    const z = zoom || 1, F = (px) => px / z;
    const out = openingShadeNodes(floor, P, zoom);
    const ws = floor && floor.bdh && floor.bdh.wall_screen;
    if (ws) {
      const x = P.X(ws[0]), y = P.Y(ws[1]);
      out.push({ tag: 'g', attrs: {}, children: [
        { tag: 'rect', attrs: { x: x - F(22), y: y - F(16), width: F(44), height: F(32), rx: F(8), fill: '#16253a', stroke: '#7cc4ff', 'stroke-width': F(2.5) } },
        { tag: 'g', attrs: { transform: `translate(${x - F(12)} ${y - F(12)}) scale(${F(1)})`, fill: 'none', stroke: '#7cc4ff', 'stroke-width': 2, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' },
          children: [{ tag: 'rect', attrs: { x: 3, y: 4, width: 18, height: 12, rx: 1.5 } }, { tag: 'path', attrs: { d: 'M9 20h6M12 16v4' } }] },
        { tag: 'text', attrs: { x, y: y + F(34), 'text-anchor': 'middle', 'font-size': F(14), fill: '#7cc4ff', 'font-family': 'Arial' }, text: 'Wall screen' },
      ] });
    }
    const sh = window.BDHShell;
    const bg = floor && floor.bdh && floor.bdh.background;
    if (sh && sh.mode() === 'trace' && bg && bg.media_id) {
      const x = P.X(bg.x), y = P.Y(bg.y), w = P.S(bg.w), hh = P.S(bg.h);
      const tr = bg.rotation ? `rotate(${bg.rotation} ${x + w / 2} ${y + hh / 2})` : '';
      out.push({ tag: 'g', attrs: { transform: tr }, children: [
        { tag: 'rect', attrs: { x, y, width: w, height: hh, fill: 'none', stroke: '#7cc4ff', 'stroke-width': F(2), 'stroke-dasharray': F(8) + ' ' + F(6) } },
      ] });
    }
    return out;
  }

  /* A device placed from the Home Assistant list arrives linked. */
  function placing(typeKey, room, floor) {
    const sh = window.BDHShell;
    const pend = sh && sh.pending();
    if (!pend || pend.shade) return false;
    if (pend.addPin) {
      return { entity: pend.entity, name: pend.name, bdh: Object.assign({}, pend.b) };
    }
    const outside = outsideAt(floor, room);
    const icon = pend.icon || suggestedIcon(pend.entity, pend.kind, pend.name);
    // The first pin makes the device; later taps add pins to it.
    if (!pend.device) pend.device = newDeviceId();
    const already = allDevices().find((d) => d.id === pend.device);
    if (already && already.pins.length) {
      return { entity: pend.entity, name: pend.name, bdh: Object.assign({}, already.b, { floor: already.b.floor || (already.floor && already.floor.id) || floor.id }) };
    }
    return { entity: pend.entity, name: pend.name, bdh: { device: pend.device, kind: pend.kind, icon: null, floor: floor.id,
      counts_as: outside ? 'outside' : 'inside', in_floor_off: BDHAdapter.defaultInFloorOff(pend.kind, icon, outside ? 'outside' : fbdh(floor).kind),
      hidden: false, in_more_controls: false } };
  }

  /* Stairs: an opening with its own BDH kind. */
  function apertureBdh(typeKey) {
    const sh = window.BDHShell;
    const k = sh && sh.apertureKind ? sh.apertureKind() : null;
    if (k) return { kind: k, shade: null };
    const map = { door: 'door', door_double: 'double', door_sliding: 'sliding', opening: 'opening', window: 'window' };
    return { kind: map[typeKey] || 'door', shade: null };
  }

  /* ---------- furniture sits flush against a wall ----------
   *
   * FPS snaps a dragged item's corner to room outlines, which are wall
   * centrelines, so a sofa pushed to a wall ended half inside it. This
   * snaps each side of a square-on piece to the inner face of a nearby
   * straight wall instead. The Snap menu can turn it off. */
  function hug(item, nx, ny, walls, pxPerFt) {
    if (S() && S().view && S().view.hug === false) return { x: nx, y: ny, hit: false };
    const p = item.props || {};
    const rot = (((Number(p.rot) || 0) % 360) + 360) % 360;
    if (rot % 90 || !walls) return { x: nx, y: ny, hit: false };
    const w = Number(p.w) || 3, hh = Number(p.h) || 3;
    const sw = rot % 180 ? hh : w, sh = rot % 180 ? w : hh;
    const cx = nx + w / 2, cy = ny + hh / 2;
    const L = cx - sw / 2, R = cx + sw / 2, T = cy - sh / 2, B = cy + sh / 2;
    const reach = 14 / (pxPerFt || 22);
    let bx = null, by = null;
    const take = (best, d) => (Math.abs(d) <= reach && (best === null || Math.abs(d) < Math.abs(best)) ? d : best);
    for (const wl of walls) {
      if (!wl || wl.hub || !wl.a || !wl.b || !wl.band || !wl.normal) continue;
      const vert = Math.abs(wl.a[0] - wl.b[0]) < 1e-6, horiz = Math.abs(wl.a[1] - wl.b[1]) < 1e-6;
      if (vert) {
        const lo = Math.min(wl.a[1], wl.b[1]), hi = Math.max(wl.a[1], wl.b[1]);
        if (B <= lo || T >= hi) continue;
        const f = wl.band.map((o) => wl.a[0] + wl.normal[0] * o);
        bx = take(bx, Math.max(...f) - L);
        bx = take(bx, Math.min(...f) - R);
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
    $('bdhClose').addEventListener('click', close);
    $('bdhCloseI').addEventListener('click', close);
    if (window.BDHShell) BDHShell.ready();
    paintStatus();
  }

  window.BDHEditor = {
    ready,
    inspector,
    saveFailed,
    saveRetrying,
    pinNodes,
    pinRadius,
    openingShadeSpots,
    backdropNodes,
    overlayNodes,
    placing,
    apertureBdh,
    publish,
    discard,
    paintStatus,
    allDevices,
    deviceById,
    deviceStatus,
    rememberEntity,
    fmtFt,
    roomSize,
    setDevice,
    removeDevice,
    suggestedIcon,
    kindForEntity,
    searchEntities,
    entityPicker,
    iconPicker,
    newDeviceId,
    floorOffTitle,
    bindShade,
    fbdh,
    widen,
    setWidth,
    parseWidth,
    opKind,
    publishBlocked,
    planEmpty,
    get saveStateNow() { return saveState; },
    ICON_NAME, LIGHT_ICONS, FURN_NAME,
    _test: { plainErrors, statusInfo, hug },
    saveState(next) {
      const was = saveState;
      saveState = next;
      clearTimeout(settleTimer);
      if (next === 'clean' && was !== 'clean') {
        // The status settles to "Draft saved" once the server says how the
        // draft compares with what guests see.
        paintStatus();
        refreshStatus();
      } else paintStatus();
      if (next === 'stale') staleBanner();
    },
  };
}());
