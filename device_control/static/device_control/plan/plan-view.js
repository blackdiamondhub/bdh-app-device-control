/* Floor plan guest view for the Controls Lights tab.
 *
 * Draws the published plan (walls, doors, windows, furniture, room names)
 * as SVG and puts a button on every placed device. Tap an off light to turn
 * it on (and open the brightness panel when it dims); tap an on light for
 * the panel; tap a shade for Up / Stop / Down; tap a fan, heater or switch
 * to switch it. Guests only ever get device ids from the server: no entity
 * ids, no photos, nothing hidden. This file never loads the editor.
 *
 * The guest page mounts it on #dc-plan. The editor's Preview mounts it on a
 * root of its own (data-preview="1"), in the editor page itself: an iframe
 * of an app page is refused on a real hub, whose proxy sends
 * "frame-ancestors <hub>" with every app response (#48).
 */
(function () {
    'use strict';

// Lay the tappable pins out on screen (positions in the plan stay put)
// so every hit area keeps GAP px from its neighbours and never covers
// another pin's centre. Hit areas are boxes, so distances are box to box.
//
// Pins whose spots clash form a group. Each pin in a group tries spots
// on a grid around its own position (half a pin apart, out to one pin
// plus GAP in each direction, so 2-D: up to 9 pins at one spot), nearest
// first, inside the plan area and clear of everything already placed.
// Pins that still find no clear spot join the nearest placed pin of
// their group, which becomes one cluster pin showing a count; tapping
// it opens a picker. So the result never overlaps, however dense.
var GAP = 8;
function arrange(items, fixed, bounds) {
    // items: {sx, sy, h (half the hit box), el}; fixed: {sx, sy, h} that
    // pins must keep clear of (drawn but not tappable), or {sx, sy, hw, hh}
    // for a box that isn't square (the zoomed room's "Whole floor" button).
    // Returns units {sx, sy, h, members: [items]} that keep GAP from each
    // other. Also the editor's, for the shades it draws on their windows.
    function clash(x, y, h, o) {
        return Math.abs(x - o.sx) < h + (o.hw != null ? o.hw : o.h) + GAP - 0.01 &&
            Math.abs(y - o.sy) < h + (o.hh != null ? o.hh : o.h) + GAP - 0.01;
    }
    function inB(x, y, h) {
        return !bounds || (x - h >= bounds.l - 0.01 && x + h <= bounds.r + 0.01 &&
            y - h >= bounds.t - 0.01 && y + h <= bounds.b + 0.01);
    }
    function clampIn(p, h) {
        if (!bounds) return;
        p.sx = Math.max(bounds.l + h, Math.min(bounds.r - h, p.sx));
        p.sy = Math.max(bounds.t + h, Math.min(bounds.b - h, p.sy));
    }
    var taken = fixed.slice(), units = [];
    function spot(x0, y0, h, reach) {
        var step = h + GAP / 2, cands = [];
        for (var i = -reach; i <= reach; i++) for (var j = -reach; j <= reach; j++) cands.push([i, j]);
        cands.sort(function (p, q) {
            return (p[0] * p[0] + p[1] * p[1]) - (q[0] * q[0] + q[1] * q[1]) ||
                p[1] - q[1] || p[0] - q[0];
        });
        for (var k = 0; k < cands.length; k++) {
            var x = x0 + cands[k][0] * step, y = y0 + cands[k][1] * step;
            if (!inB(x, y, h)) continue;
            if (taken.some(function (o) { return clash(x, y, h, o); })) continue;
            return { sx: x, sy: y };
        }
        return null;
    }
    items.forEach(function (i) { clampIn(i, i.h); });
    // Groups: pins whose own spots clash, transitively.
    var group = items.map(function (_, k) { return k; });
    function root(k) { while (group[k] !== k) k = group[k] = group[group[k]]; return k; }
    for (var a = 0; a < items.length; a++) for (var b = a + 1; b < items.length; b++) {
        if (clash(items[a].sx, items[a].sy, items[a].h, items[b])) group[root(a)] = root(b);
    }
    var groups = {};
    items.forEach(function (i, k) { (groups[root(k)] = groups[root(k)] || []).push(i); });
    var list = Object.keys(groups).map(function (k) { return groups[k]; });
    list.sort(function (p, q) { return q.length - p.length; });
    list.forEach(function (g) {
        // Each pin takes the nearest clear spot around its own position.
        var mine = [], left = [];
        g.forEach(function (i) {
            var s = spot(i.sx, i.sy, i.h, 2);
            if (!s) { left.push(i); return; }
            var u = { sx: s.sx, sy: s.sy, h: i.h, members: [i] };
            taken.push(u); mine.push(u);
        });
        // Pins left without a clear spot can't be separated: each joins
        // the nearest placed pin of its group, which becomes a cluster
        // showing a count (no new spot needed, so nothing can overlap).
        left.forEach(function (i) {
            var pool = mine.length ? mine : units, near = null, best = Infinity;
            pool.forEach(function (u) {
                var dd = Math.pow(u.sx - i.sx, 2) + Math.pow(u.sy - i.sy, 2);
                if (dd < best) { best = dd; near = u; }
            });
            if (near) { near.members.push(i); return; }
            var s = spot(i.sx, i.sy, i.h, 4) || { sx: i.sx, sy: i.sy };
            var u = { sx: s.sx, sy: s.sy, h: i.h, members: [i] };
            taken.push(u); mine.push(u);
        });
        units = units.concat(mine);
    });
    return units;
}

function mount(root) {
    var dead = false;         // destroy() ran: late responses and timers do nothing

    var URLS = {
        plan: root.dataset.planUrl,
        states: root.dataset.statesUrl,
        action: root.dataset.actionUrl,
        floorOff: root.dataset.floorOffUrl
    };
    // Admin preview of the draft: the server sets data-preview only for an admin.
    var PREVIEW = root.dataset.preview === '1';
    var POLL_MS = 5000;
    var ROUND = { light: true };
    var NS = 'http://www.w3.org/2000/svg';
    var ICON = window.BDHPlanIcons;

    var plan = null;          // guest doc from the server
    var states = {};          // device_id -> state
    var haDown = false;
    var group = 'indoor';     // 'indoor' | 'outside'
    var floorId = null;
    var busy = {};            // device_id -> until (ms), skip poll overwrite
    var busyOwner = {};       // device_id -> the cover press token that set busy (else absent)
    // Cover Up / Stop / Down (#80). A committed press per device, kept apart
    // from the HA readings so a redraw draws the button the same way:
    // {token, action, phase: 'pressed' | 'sent' | 'notsent' | 'unconfirmed'}.
    var presses = {};
    var pressSeq = 0;
    // A press still under the finger or key (not yet a click): the panel
    // isn't rebuilt until it ends, so the button that gets the click is the
    // one that got the press. {id, action, btn, pointerId}
    var gesture = null;
    var panelStale = false;   // a repaint was held back by the gesture
    var PRESS_MS = (function () {
        var o = { sent: 1500, result: 3000, no_reply: 8000 };
        try {
            var c = JSON.parse(root.dataset.pressMs || '{}');
            for (var k in c) if (typeof c[k] === 'number') o[k] = c[k];
        } catch (e) { /* defaults */ }
        return o;
    })();
    // Tests slow the regular poll (DC_PRESS_FEEDBACK "poll") to tell it
    // apart from the read a press schedules.
    if (PRESS_MS.poll > 0) POLL_MS = PRESS_MS.poll;
    var pollTimer = null;
    var openPanel = null;     // {device, el}
    var view = null;          // {minX, minY, w, h} in plan units: what the stage shows
    var floorView = null;     // the whole floor's bounds
    var devById = {};

    // ── helpers ────────────────────────────────────────────────────────

    function el(tag, cls, text) {
        var e = document.createElement(tag);
        if (cls) e.className = cls;
        if (text != null) e.textContent = text;
        return e;
    }
    function svg(tag, attrs, parent) {
        var e = document.createElementNS(NS, tag);
        for (var k in attrs) e.setAttribute(k, attrs[k]);
        if (parent) parent.appendChild(e);
        return e;
    }
    // The page's own toast (no hub around it) is a polite status region,
    // mounted empty with the shell so a screen reader is already watching
    // it when the first message lands.
    function toastRegion() {
        var t = document.getElementById('dcp-toast');
        if (t && root.contains(t)) return t;
        t = root.appendChild(el('div', 'dcp-toast'));
        t.id = 'dcp-toast';
        t.setAttribute('role', 'status');
        t.setAttribute('aria-live', 'polite');
        t.setAttribute('aria-atomic', 'true');
        return t;
    }
    // Puts msg in a status region at once (never a blank or a lost message).
    // The same words again get a no-break space added or dropped, so the
    // region still changes and a screen reader reads the repeat.
    function speak(region, msg) {
        region.textContent = region.textContent === msg ? msg + '\u00a0' : msg;
    }
    function toast(msg) {
        if (dead) return;   // the view is gone (Back to editing): no toast in the editor
        // The SDK's bdh.toast returns false when the page isn't in the hub: draw it here then.
        if (!(window.bdh && typeof window.bdh.toast === 'function' && window.bdh.toast(msg) !== false)) {
            var t = toastRegion();
            speak(t, msg);
            t.classList.add('show');
            clearTimeout(t._h);
            t._h = setTimeout(function () { t.classList.remove('show'); }, 3500);
        }
    }
    function csrf() {
        // The SDK's CSRF cookie is app-prefixed and HttpOnly, so the page
        // renders the token (like legacy Controls and the editor).
        return root.dataset.csrf || '';
    }
    function post(url, body, signal) {
        if (PREVIEW) body.preview = true;
        return fetch(url, {
            method: 'POST', credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf() },
            body: JSON.stringify(body),
            signal: signal
        }).then(function (r) {
            return r.json().catch(function () { return {}; }).then(function (j) {
                j._status = r.status;
                return j;
            });
        });
    }
    function lc(s) { return (s || '').toLowerCase(); }
    function lcFirst(s) { return (s || '').replace(/^./, function (c) { return c.toLowerCase(); }); }

    function floorsOf(kind) {
        return plan.floors.filter(function (f) { return f.kind === kind; });
    }
    function floorName(id) {
        for (var i = 0; i < plan.floors.length; i++) if (plan.floors[i].id === id) return plan.floors[i].name;
        return '';
    }
    function isOn(id) {
        var s = states[id];
        if (!s) return false;
        return s.state === 'on' || s.state === 'open' || s.state === 'opening';
    }
    function isDead(id) {
        var s = states[id];
        return !!s && (s.state === 'missing' || s.state === 'unavailable' || s.state === 'offline' ||
            s.state === 'needs_permission');
    }
    // Not known: no state read for this plan revision yet, or the read
    // failed before any state arrived (or HA says "unknown"). Never treated
    // as off: the pin stays neutral, a tap switches nothing, and the sheet
    // offers no on/off action ("Checking…" while the read is out, "Not
    // responding right now" once it failed) until a state arrives.
    function pending(id) {
        var s = states[id];
        if (isDead(id)) return false;
        return !s || !s.state || s.state === 'unknown';
    }
    function lightsOnFloor(fid, inFloorOffOnly) {
        return plan.devices.filter(function (d) {
            return d.kind === 'light' && d.floor === fid && isOn(d.id) &&
                (inFloorOffOnly == null || d.in_floor_off === inFloorOffOnly);
        });
    }

    // ── shell ──────────────────────────────────────────────────────────

    var ui = {};
    var PHONE = window.matchMedia ? window.matchMedia('(max-width: 600px)') : { matches: false };
    // "You are here" shows only on the BDH Display kiosk (the APK puts
    // window.BDHDisplay in every frame and adds BDHDisplay/<v> to the UA).
    var KIOSK = ('BDHDisplay' in window) || /\bBDHDisplay\//.test(navigator.userAgent || '');
    var zoomRoom = null;      // phone: the room zoomed into, or null for the whole floor
    var rooms = [];           // this floor's rooms: {id, name, pts}
    // Mirror plan: this screen shows the plan flipped left to right, top to
    // bottom, or both (how the house looks from where the screen hangs).
    // View only: the plan is untouched, and it is remembered on this
    // display, not in the plan, as {"h": bool, "v": bool} (both off: no
    // entry). An older screen's "1" means left to right only; anything else
    // means neither. Controls only: the editor's Preview shows the plan as
    // drawn, with no toggles, and never reads or writes the setting.
    var MIRROR_KEY = 'dc.plan.mirror';
    function readMirror(raw) {
        if (raw === '1') return { h: true, v: false };
        try {
            var m = JSON.parse(raw);
            if (m && typeof m === 'object') return { h: m.h === true, v: m.v === true };
        } catch (e) { /* not ours */ }
        return { h: false, v: false };
    }
    function storeMirror() {
        try {
            if (mirror.h || mirror.v) localStorage.setItem(MIRROR_KEY, JSON.stringify({ h: mirror.h, v: mirror.v }));
            else localStorage.removeItem(MIRROR_KEY);
        } catch (e) { /* private mode */ }
    }
    var mirror = { h: false, v: false };
    if (!PREVIEW) {
        var mirrorRaw = null;
        try { mirrorRaw = localStorage.getItem(MIRROR_KEY); } catch (e) { /* private mode */ }
        mirror = readMirror(mirrorRaw);
        if (mirrorRaw === '1') storeMirror();   // the old Mirror toggle's "On", in the new form
    }
    function setMirror(axis, on) {
        mirror[axis] = on;
        storeMirror();
        paintMirror();
        closePanel();
        drawFloor();
        renderButtons();
    }
    function paintMirror() {
        root.classList.toggle('dcp-mirrored', mirror.h || mirror.v);
        root.classList.toggle('dcp-mirror-h', mirror.h);
        root.classList.toggle('dcp-mirror-v', mirror.v);
        if (!ui.mirrorRows) return;
        ui.mirrorRows.forEach(function (r) {
            var on = mirror[r.dataset.axis];
            r.classList.toggle('active', on);
            r.setAttribute('aria-pressed', on ? 'true' : 'false');
            r.querySelector('.dcp-mirror-state').textContent = on ? 'On' : 'Off';
        });
    }

    function buildShell() {
        root.textContent = '';
        root.classList.add('dcp-ready');
        ui.cell = el('div', 'dcp-cell');
        ui.stage = el('div', 'dcp-stage');
        ui.cell.appendChild(ui.stage);
        ui.svg = svg('svg', { 'class': 'dcp-svg', role: 'img', 'aria-label': 'Floor plan' });
        ui.stage.appendChild(ui.svg);
        ui.names = el('div', 'dcp-layer dcp-names');
        ui.stage.appendChild(ui.names);
        ui.layer = el('div', 'dcp-layer');
        ui.stage.appendChild(ui.layer);
        ui.back = el('button', 'dcp-back', '‹ Whole floor');
        ui.back.type = 'button';
        ui.back.hidden = true;
        ui.back.addEventListener('click', function (e) { e.stopPropagation(); zoomTo(null); });
        ui.stage.appendChild(ui.back);
        ui.status = el('div', 'dcp-stage-msg');
        ui.status.hidden = true;
        ui.stage.appendChild(ui.status);

        ui.side = el('div', 'dcp-side');
        ui.tabsRow = el('div', 'dcp-tabsrow');
        ui.seg = el('div', 'dcp-card dcp-seg');
        ui.floorTabs = el('div', 'dcp-card dcp-seg dcp-floors');
        ui.tabsRow.appendChild(ui.seg);
        ui.tabsRow.appendChild(ui.floorTabs);
        if (!PREVIEW) buildViewOpts();
        paintMirror();
        ui.summary = el('div', 'dcp-card dcp-summary');
        ui.more = el('button', 'dcp-card dcp-more');
        ui.more.type = 'button';
        ui.more.addEventListener('click', openMore);
        ui.legend = buildLegend();

        // Phone order: tabs row, plan, summary, more, legend (CSS order).
        ui.side.appendChild(ui.tabsRow);
        if (ui.viewOpts) ui.side.appendChild(ui.viewOpts);
        ui.side.appendChild(ui.summary);
        ui.side.appendChild(ui.more);
        ui.side.appendChild(ui.legend);
        root.appendChild(ui.cell);
        root.appendChild(ui.side);
        // Both status regions exist, empty, before any command is sent.
        toastRegion();
        liveRegion();

        ui.stage.addEventListener('click', function (e) {
            if (e.target.closest && e.target.closest('.dcp-btn, .dcp-panel, .dcp-back')) return;
            if (openPanel) { closePanel(); return; }
            if (PHONE.matches && !zoomRoom) {
                var room = roomAtClient(e.clientX, e.clientY);
                if (room) zoomTo(room);
            }
        });
        if (resizeObs) resizeObs.disconnect();
        if (window.ResizeObserver) { resizeObs = new ResizeObserver(layout); resizeObs.observe(ui.cell); }
        else if (!resizeObs) { window.addEventListener('resize', layout); resizeObs = { disconnect: function () { window.removeEventListener('resize', layout); } }; }
        if (PHONE.addEventListener && !phoneHooked) { PHONE.addEventListener('change', onPhoneChange); phoneHooked = true; }
    }
    // The "Mirror plan" card: two On/Off toggles, one per direction (both on
    // flips both ways). In the side column under the tabs, the toggles side
    // by side and no visible heading (the group keeps it as its name); last
    // on a phone, stacked under a heading. Controls only (not in Preview).
    function buildViewOpts() {
        ui.viewOpts = el('div', 'dcp-card dcp-viewopts dcp-mirror-card');
        ui.viewOpts.setAttribute('role', 'group');
        ui.viewOpts.setAttribute('aria-label', 'Mirror plan');
        var title = el('div', 'dcp-mirror-title dcp-phone-only', 'Mirror plan');
        title.setAttribute('aria-hidden', 'true');
        ui.viewOpts.appendChild(title);
        var pair = el('div', 'dcp-mirror-pair');
        ui.viewOpts.appendChild(pair);
        var ICON = '<svg class="dcp-mirror-ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"' +
            ' stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><g%T><path d="M12 3v18" stroke-dasharray="2 3"/>' +
            '<path d="M9 7 3 17h6z"/><path d="m15 7 6 10h-6z"/></g></svg>';
        ui.mirrorRows = [['h', 'Flip horizontally', 'Flip the plan left to right on this screen', ''],
            ['v', 'Flip vertically', 'Flip the plan top to bottom on this screen', ' transform="rotate(90 12 12)"']]
            .map(function (a) {
                var r = el('button', 'dcp-mirror');
                r.type = 'button';
                r.dataset.axis = a[0];
                r.title = a[2];
                r.innerHTML = ICON.replace('%T', a[3]);
                r.appendChild(el('span', 'dcp-mirror-name', a[1]));
                // Its state in words, so Off reads as a setting, not a dimmed button.
                r.appendChild(el('span', 'dcp-mirror-state', 'Off'));
                r.addEventListener('click', function () { setMirror(a[0], !mirror[a[0]]); });
                pair.appendChild(r);
                return r;
            });
        ui.viewOpts.appendChild(el('div', 'dcp-mirror-hint', 'Changes this screen only.'));
    }
    var resizeObs = null;
    var phoneHooked = false;
    function onPhoneChange() { if (plan) { zoomRoom = null; renderAll(); } }

    function buildLegend() {
        var c = el('div', 'dcp-card dcp-legend');
        function row(d, st, text, cls) {
            var r = el('div', 'dcp-legend-row' + (cls ? ' ' + cls : ''));
            if (d) {
                var b = makeButton(d, 'dcp-legend-btn', st);
                b.disabled = true;
                b.setAttribute('aria-hidden', 'true');
                r.appendChild(b);
            }
            r.appendChild(el('span', '', text));
            c.appendChild(r);
        }
        var lamp = { id: '', label: '', kind: 'light', icon: 'ceiling' };
        row(lamp, { state: 'on' }, 'On');
        row(lamp, { state: 'off' }, 'Off');
        row(lamp, { state: 'on', brightness: 60, dimmable: true },
            "Tap a light that's off to turn it on. Tap a light that's on to dim it or turn it off. The ring shows how bright.", 'dcp-wide-only');
        row({ id: '', label: '', kind: 'fan', icon: 'fan' }, { state: 'on' },
            'Square buttons are fans, heaters and shades. Tap a fan or heater to switch it. Tap a shade icon for Up, Stop and Down.');
        // Only while a shade on the plan shown can be set part way (paintLegend).
        row(null, null, 'Drag the slider to set how far the shade opens.', 'dcp-legend-slider');
        ui.legendSlider = c.lastChild;
        ui.legendSlider.hidden = true;
        row(null, null, 'Tap a room to zoom in.', 'dcp-phone-only');
        return c;
    }
    function paintLegend() {
        if (!ui.legendSlider) return;
        ui.legendSlider.hidden = !(plan && floorId && plan.pins.filter(function (p) { return p.floor === floorId; })
            .concat(shadeSpots()).some(function (sp) {
                var d = devById[sp.device];
                return d && d.kind === 'shade' && (states[d.id] || {}).positionable;
            }));
    }

    function renderSegments() {
        ui.seg.textContent = '';
        var outside = floorsOf('outside');
        ui.seg.hidden = outside.length === 0 || floorsOf('indoor').length === 0;
        [['indoor', 'Inside'], ['outside', 'Outside']].forEach(function (g) {
            var b = el('button', 'dcp-seg-btn' + (group === g[0] ? ' active' : ''), g[1]);
            b.type = 'button';
            var anyOn = plan.devices.some(function (d) {
                return d.kind === 'light' && isOn(d.id) &&
                    floorsOf(g[0]).some(function (f) { return f.id === d.floor; });
            });
            if (anyOn && group !== g[0]) b.appendChild(el('span', 'dcp-dot'));
            b.addEventListener('click', function () {
                if (group === g[0]) return;
                group = g[0];
                zoomRoom = null;
                closePanel();
                pickDefaultFloor();
                renderAll();
            });
            ui.seg.appendChild(b);
        });
        var fl = floorsOf(group);
        ui.floorTabs.textContent = '';
        ui.floorTabs.hidden = fl.length < 2;
        fl.forEach(function (f) {
            var b = el('button', 'dcp-seg-btn' + (f.id === floorId ? ' active' : ''));
            b.appendChild(el('span', 'dcp-long', f.name));
            // Phone: the floor tabs share a row with Inside/Outside.
            b.appendChild(el('span', 'dcp-short', f.name.replace(/\s+(floor|level)$/i, '')));
            b.type = 'button';
            b.addEventListener('click', function () {
                if (floorId === f.id) return;
                floorId = f.id;
                zoomRoom = null;
                closePanel();
                renderAll();
            });
            ui.floorTabs.appendChild(b);
        });
    }

    function pickDefaultFloor() {
        var fl = floorsOf(group);
        if (!fl.length) { floorId = null; return; }
        if (fl.some(function (f) { return f.id === floorId; })) return;
        // The floor with the most devices on it reads as "the main floor".
        var best = fl[0], n = -1;
        fl.forEach(function (f) {
            var c = plan.pins.filter(function (p) { return p.floor === f.id; }).length;
            if (c > n) { n = c; best = f; }
        });
        floorId = best.id;
    }

    // ── plan drawing ───────────────────────────────────────────────────

    function verticesById() {
        var m = {};
        plan.vertices.forEach(function (v) { m[v.id] = v; });
        return m;
    }

    function drawFloor() {
        var s = ui.svg;
        while (s.firstChild) s.removeChild(s.firstChild);
        if (!floorId) { view = null; return; }
        var V = verticesById();
        var edges = plan.edges.filter(function (e) { return e.floor === floorId; });
        var E = {};
        edges.forEach(function (e) { E[e.id] = e; });
        var floorRooms = plan.rooms.filter(function (r) { return r.floor === floorId; });
        var furn = plan.furniture.filter(function (f) { return f.floor === floorId; });
        var openings = plan.openings.filter(function (o) { return E[o.edge]; });

        // Bounds: walls, furniture and pins.
        var xs = [], ys = [];
        edges.forEach(function (e) { [V[e.v1], V[e.v2]].forEach(function (v) { xs.push(v.x); ys.push(v.y); }); });
        furn.forEach(function (f) {
            var r = Math.max(f.w, f.h) / 2;
            xs.push(f.x - r, f.x + r); ys.push(f.y - r, f.y + r);
        });
        plan.pins.forEach(function (p) { if (p.floor === floorId) { xs.push(p.x); ys.push(p.y); } });
        shadeSpots().forEach(function (p) { xs.push(p.x); ys.push(p.y); });   // a shade button moved off its window
        if (!xs.length) { xs = [0, 100]; ys = [0, 100]; }
        var minX = Math.min.apply(null, xs), maxX = Math.max.apply(null, xs);
        var minY = Math.min.apply(null, ys), maxY = Math.max.apply(null, ys);
        var pad = Math.max(maxX - minX, maxY - minY) * 0.03 + 12;
        floorView = { minX: minX - pad, minY: minY - pad, w: maxX - minX + 2 * pad, h: maxY - minY + 2 * pad };
        view = zoomRoom ? zoomView(zoomRoom) : floorView;
        s.setAttribute('viewBox', [view.minX, view.minY, view.w, view.h].join(' '));
        s.setAttribute('preserveAspectRatio', 'xMidYMid meet');
        ui.stage.style.setProperty('--dcp-aspect', String(view.w / view.h));
        root.classList.toggle('dcp-zoomed', !!zoomRoom);
        ui.back.hidden = !zoomRoom;

        var defs = svg('defs', {}, s);
        var hatch = svg('pattern', { id: 'dcp-hatch', width: 12, height: 12, patternUnits: 'userSpaceOnUse',
            patternTransform: 'rotate(45)' }, defs);
        svg('line', { x1: 0, y1: 0, x2: 0, y2: 12, 'class': 'dcp-hatch-line' }, hatch);

        // Mirrored: the drawing flips about the view's middle, left to right,
        // top to bottom or both. Names and pins are HTML placed through
        // toScreen(), which flips the same way, so text and icons stay upright.
        var flip = svg('g', { 'class': 'dcp-flip' }, s);
        if (mirror.h || mirror.v) {
            flip.setAttribute('transform', 'matrix(' + (mirror.h ? -1 : 1) + ' 0 0 ' + (mirror.v ? -1 : 1) + ' ' +
                (mirror.h ? 2 * view.minX + view.w : 0) + ' ' + (mirror.v ? 2 * view.minY + view.h : 0) + ')');
        }
        var gRooms = svg('g', { 'class': 'dcp-rooms' }, flip);
        var gFurn = svg('g', { 'class': 'dcp-furn' }, flip);
        var gWalls = svg('g', { 'class': 'dcp-walls' }, flip);
        var gOpen = svg('g', { 'class': 'dcp-openings' }, flip);

        rooms = [];
        floorRooms.forEach(function (r) {
            var pts = r.loop.map(function (st) {
                var e = E[st.edge];
                return V[st.reversed ? e.v2 : e.v1];
            });
            if (pts.some(function (p) { return !p; })) return;
            var d = 'M' + pts.map(function (p) { return p.x + ' ' + p.y; }).join('L') + 'Z';
            svg('path', { d: d, 'class': 'dcp-room' + (r.outdoor ? ' outdoor' : '') + (zoomRoom && zoomRoom.id === r.id ? ' zoomed' : '') }, gRooms);
            rooms.push({ id: r.id, name: r.name, pts: pts, at: labelPoint(pts) });
        });

        furn.forEach(function (f) { drawFurniture(gFurn, f); });

        edges.forEach(function (e) {
            var a = V[e.v1], b = V[e.v2];
            svg('line', { x1: a.x, y1: a.y, x2: b.x, y2: b.y, 'class': 'dcp-wall ' + e.kind }, gWalls);
        });

        openings.forEach(function (o) { drawOpening(gOpen, o, V[E[o.edge].v1], V[E[o.edge].v2]); });

        // A shade's button moved off its window (#67): a thin line back to
        // the window's middle. In the flipped group, so Mirror flips it too.
        var gLead = svg('g', { 'class': 'dcp-leaders' }, flip);
        openings.forEach(function (o) {
            var so = o.shade_offset;
            if (!o.device || !devById[o.device] || !so || (!so.x && !so.y)) return;
            var a = V[E[o.edge].v1], b = V[E[o.edge].v2], len = Math.hypot(b.x - a.x, b.y - a.y) || 1;
            var mx = a.x + ((b.x - a.x) * o.offset) / len, my = a.y + ((b.y - a.y) * o.offset) / len;
            svg('line', { x1: mx, y1: my, x2: mx + so.x, y2: my + so.y, 'class': 'dcp-leader', 'data-opening': o.id }, gLead);
        });
    }

    // A point inside the polygon, near its centre, for the room name.
    function labelPoint(pts) {
        var a = 0, cx = 0, cy = 0;
        for (var i = 0; i < pts.length; i++) {
            var p = pts[i], q = pts[(i + 1) % pts.length];
            var k = p.x * q.y - q.x * p.y;
            a += k; cx += (p.x + q.x) * k; cy += (p.y + q.y) * k;
        }
        if (Math.abs(a) < 1e-6) return pts[0];
        var c = { x: cx / (3 * a), y: cy / (3 * a) };
        if (inside(c, pts)) return c;
        // Concave room: use the middle of the widest horizontal run through the centre.
        var xs = [];
        for (var j = 0; j < pts.length; j++) {
            var u = pts[j], w = pts[(j + 1) % pts.length];
            if ((u.y > c.y) !== (w.y > c.y)) xs.push(u.x + (c.y - u.y) * (w.x - u.x) / (w.y - u.y));
        }
        xs.sort(function (m, n) { return m - n; });
        var best = null, bw = -1;
        for (var k2 = 0; k2 + 1 < xs.length; k2 += 2) {
            if (xs[k2 + 1] - xs[k2] > bw) { bw = xs[k2 + 1] - xs[k2]; best = (xs[k2] + xs[k2 + 1]) / 2; }
        }
        return best == null ? c : { x: best, y: c.y };
    }
    function inside(p, pts) {
        var r = false;
        for (var i = 0, j = pts.length - 1; i < pts.length; j = i++) {
            var a = pts[i], b = pts[j];
            if ((a.y > p.y) !== (b.y > p.y) && p.x < (b.x - a.x) * (p.y - a.y) / (b.y - a.y) + a.x) r = !r;
        }
        return r;
    }
    // Whether the rectangle (plan units) lies wholly inside the room's
    // polygon. Its four corners inside isn't enough: in an L-shaped or
    // notched room a wall can cut across the rectangle between them. So no
    // room corner may sit strictly inside it and no wall may cross its sides.
    function rectInside(rc, pts) {
        var cs = [{ x: rc.l, y: rc.t }, { x: rc.r, y: rc.t }, { x: rc.r, y: rc.b }, { x: rc.l, y: rc.b }];
        if (!cs.every(function (c) { return inside(c, pts); })) return false;
        function cross(o, a, b) { return (a.x - o.x) * (b.y - o.y) - (a.y - o.y) * (b.x - o.x); }
        function crosses(p1, p2, q1, q2) {
            var d1 = cross(q1, q2, p1), d2 = cross(q1, q2, p2), d3 = cross(p1, p2, q1), d4 = cross(p1, p2, q2);
            return ((d1 > 0 && d2 < 0) || (d1 < 0 && d2 > 0)) && ((d3 > 0 && d4 < 0) || (d3 < 0 && d4 > 0));
        }
        for (var i = 0, j = pts.length - 1; i < pts.length; j = i++) {
            var a = pts[i], b = pts[j];
            if (a.x > rc.l && a.x < rc.r && a.y > rc.t && a.y < rc.b) return false;
            for (var k = 0; k < 4; k++) if (crosses(a, b, cs[k], cs[(k + 1) % 4])) return false;
        }
        return true;
    }

    function drawOpening(g, o, a, b) {
        var len = Math.hypot(b.x - a.x, b.y - a.y);
        if (!len) return;
        var ux = (b.x - a.x) / len, uy = (b.y - a.y) / len;
        var nx = -uy, ny = ux;                      // left of v1 -> v2
        var side = o.swing === 'left' ? 1 : -1;
        var s0 = o.offset - o.width / 2, s1 = o.offset + o.width / 2;
        var p0 = { x: a.x + ux * s0, y: a.y + uy * s0 }, p1 = { x: a.x + ux * s1, y: a.y + uy * s1 };
        if (o.kind !== 'window') {
            svg('line', { x1: p0.x, y1: p0.y, x2: p1.x, y2: p1.y, 'class': 'dcp-gap' }, g);
        }
        function leaf(h, tip, w) {
            // A door leaf from hinge h, open at 90 degrees, and its swing arc to tip.
            var ox = h.x + nx * side * w, oy = h.y + ny * side * w;
            svg('line', { x1: h.x, y1: h.y, x2: ox, y2: oy, 'class': 'dcp-door' }, g);
            var sweep = side * ((tip.x - h.x) * ny - (tip.y - h.y) * nx) > 0 ? 1 : 0;
            svg('path', { d: 'M' + ox + ' ' + oy + 'A' + w + ' ' + w + ' 0 0 ' + sweep + ' ' + tip.x + ' ' + tip.y,
                'class': 'dcp-swing' }, g);
        }
        if (o.kind === 'window') {
            var off = 3;
            svg('line', { x1: p0.x + nx * off, y1: p0.y + ny * off, x2: p1.x + nx * off, y2: p1.y + ny * off, 'class': 'dcp-window' }, g);
            svg('line', { x1: p0.x - nx * off, y1: p0.y - ny * off, x2: p1.x - nx * off, y2: p1.y - ny * off, 'class': 'dcp-window' }, g);
        } else if (o.kind === 'door') {
            if (o.hinge === 'start') leaf(p0, p1, o.width); else leaf(p1, p0, o.width);
        } else if (o.kind === 'double') {
            var mid = { x: (p0.x + p1.x) / 2, y: (p0.y + p1.y) / 2 };
            leaf(p0, mid, o.width / 2);
            leaf(p1, mid, o.width / 2);
        } else if (o.kind === 'sliding') {
            var q = 3, m2 = { x: (p0.x + p1.x) / 2 + ux * 6, y: (p0.y + p1.y) / 2 + uy * 6 };
            var m1 = { x: (p0.x + p1.x) / 2 - ux * 6, y: (p0.y + p1.y) / 2 - uy * 6 };
            svg('line', { x1: p0.x + nx * q, y1: p0.y + ny * q, x2: m2.x + nx * q, y2: m2.y + ny * q, 'class': 'dcp-door' }, g);
            svg('line', { x1: m1.x - nx * q, y1: m1.y - ny * q, x2: p1.x - nx * q, y2: p1.y - ny * q, 'class': 'dcp-door' }, g);
        }
    }

    // Furniture: an outline in the plan's own units, centred on x, y.
    function drawFurniture(g, f) {
        var w = f.w, h = f.h, x = -w / 2, y = -h / 2;
        var t = 'translate(' + f.x + ' ' + f.y + ') rotate(' + (f.rotation || 0) + ')' + (f.mirror ? ' scale(-1 1)' : '');
        var gg = svg('g', { transform: t, 'class': 'dcp-f dcp-f-' + f.kind }, g);
        function rect(rx, ry, rw, rh, r) { svg('rect', { x: rx, y: ry, width: rw, height: rh, rx: r || 0 }, gg); }
        function line(x1, y1, x2, y2) { svg('line', { x1: x1, y1: y1, x2: x2, y2: y2 }, gg); }
        var k = f.kind, m = Math.min(w, h);
        if (k === 'round_table' || k === 'plant' || (k === 'hot_tub' && w === h)) {
            svg('ellipse', { cx: 0, cy: 0, rx: w / 2, ry: h / 2 }, gg);
        } else if (k === 'sofa' || k === 'sectional' || k === 'armchair') {
            var arm = Math.min(w * 0.12, m * 0.25), back = h * 0.25;
            rect(x, y, w, h, m * 0.08);
            line(x + arm, y + back, x + w - arm, y + back);
            line(x + arm, y + back, x + arm, y + h);
            line(x + w - arm, y + back, x + w - arm, y + h);
        } else if (k.indexOf('bed') === 0 || k === 'bunk_bed' || k === 'crib') {
            rect(x, y, w, h, 2);
            var pw = (w - 12) / (w > 50 ? 2 : 1), ph = Math.min(h * 0.14, 14);
            rect(x + 4, y + 4, pw - 2, ph, 3);
            if (w > 50) rect(x + 8 + pw - 2, y + 4, pw - 2, ph, 3);
            line(x, y + h * 0.3, x + w, y + h * 0.3);
        } else if (k === 'stairs') {
            rect(x, y, w, h);
            var n = Math.max(3, Math.round(h / 11));
            for (var i = 1; i < n; i++) line(x, y + (h * i) / n, x + w, y + (h * i) / n);
        } else if (k === 'spiral_stairs') {
            svg('circle', { cx: 0, cy: 0, r: m / 2 }, gg);
            for (var j = 0; j < 8; j++) {
                var an = (j * Math.PI) / 4;
                line(0, 0, (Math.cos(an) * m) / 2, (Math.sin(an) * m) / 2);
            }
        } else if (k === 'bathtub' || k === 'sink' || k === 'vanity') {
            rect(x, y, w, h, 3);
            svg('ellipse', { cx: 0, cy: 0, rx: w * 0.38, ry: h * 0.32 }, gg);
        } else if (k === 'toilet') {
            rect(x, y, w, h * 0.3, 2);
            svg('ellipse', { cx: 0, cy: y + h * 0.65, rx: w * 0.4, ry: h * 0.35 }, gg);
        } else if (k === 'rug') {
            rect(x, y, w, h, 2);
            gg.classList.add('dashed');
        } else if (k === 'range') {
            rect(x, y, w, h, 2);
            [[-1, -1], [1, -1], [-1, 1], [1, 1]].forEach(function (p) {
                svg('circle', { cx: (p[0] * w) / 4, cy: (p[1] * h) / 4, r: m * 0.15 }, gg);
            });
        } else if (k === 'fireplace' || k === 'wood_stove') {
            rect(x, y, w, h, 2);
            rect(x + w * 0.2, y + h * 0.35, w * 0.6, h * 0.5, 2);
        } else {
            rect(x, y, w, h, Math.min(4, m * 0.1));
        }
    }

    // ── device buttons ─────────────────────────────────────────────────

    function shadeSpots() {
        // Shades bound to a window or door sit in its middle, or where the
        // admin dragged the button to (shade_offset, inches from the middle).
        var V = verticesById(), E = {}, out = [];
        plan.edges.forEach(function (e) { E[e.id] = e; });
        plan.openings.forEach(function (o) {
            var e = E[o.edge];
            if (!o.device || !e || e.floor !== floorId) return;
            var a = V[e.v1], b = V[e.v2], len = Math.hypot(b.x - a.x, b.y - a.y) || 1;
            var so = o.shade_offset || { x: 0, y: 0 };
            out.push({ device: o.device, opening: o.id, x: a.x + ((b.x - a.x) * o.offset) / len + so.x, y: a.y + ((b.y - a.y) * o.offset) / len + so.y });
        });
        return out;
    }

    function renderButtons() {
        ui.layer.textContent = '';
        ui.names.textContent = '';
        if (!floorId) return;
        var overview = PHONE.matches && !zoomRoom;
        var spots = plan.pins.filter(function (p) { return p.floor === floorId; })
            .map(function (p) { return { device: p.device, x: p.x, y: p.y }; })
            .concat(shadeSpots());
        spots.forEach(function (sp) {
            var d = devById[sp.device];
            if (!d) return;   // not linked or hidden: the server already left it out
            // Phone whole-floor view: status dots; the rooms are the tap
            // targets. A pin outside every room (a garden light on an
            // Outside floor with no rooms) has no room to zoom into, so its
            // dot is tappable itself, with a 48 px hit area, and opens its sheet.
            var loose = overview && !rooms.some(function (r) { return inside(sp, r.pts); });
            var b = makeButton(d, overview ? (loose ? 'dot loose' : 'dot') : '');
            if (overview && !loose) { b.tabIndex = -1; b.setAttribute('aria-hidden', 'true'); }
            b._pos = sp;
            ui.layer.appendChild(b);
        });
        rooms.forEach(function (r) {
            if (!r.name) return;
            var n = el('div', 'dcp-room-name', r.name);
            n._room = r;
            ui.names.appendChild(n);
        });
        var fl = plan.floors.filter(function (f) { return f.id === floorId; })[0];
        if (KIOSK && fl && fl.wall_screen) {
            var here = el('div', 'dcp-here');
            here.appendChild(el('i'));
            here.appendChild(el('span', '', 'You are here'));
            here._pos = fl.wall_screen;
            ui.layer.appendChild(here);
        }
        layout();
    }

    var RING = '<svg class="dcp-ring" viewBox="0 0 44 44" aria-hidden="true"><circle class="trk" cx="22" cy="22" r="20"/>' +
        '<circle class="lvl" cx="22" cy="22" r="20" pathLength="100" stroke-dasharray="0 100"/></svg>';

    function makeButton(d, extraCls, st) {
        var b = el('button', 'dcp-btn ' + (ROUND[d.kind] ? 'round' : 'square') + (extraCls ? ' ' + extraCls : ''));
        b.type = 'button';
        b.dataset.device = d.id;
        b.innerHTML = ICON.svg(d.icon || defaultIcon(d)) + (ROUND[d.kind] ? RING : '');
        b.addEventListener('click', function (e) {
            e.stopPropagation();
            if (b.classList.contains('loose') && !isDead(d.id) && !(haDown && !states[d.id])) return showPanel(d, b);
            tap(d, b);
        });
        paintButton(b, d, st);
        return b;
    }

    function defaultIcon(d) {
        return { light: 'ceiling', shade: 'shade', fan: 'fan', heater: 'heater' }[d.kind] || 'switch';
    }

    function paintButton(b, d, st) {
        var s = st || states[d.id] || {};
        var on = st ? st.state === 'on' : isOn(d.id), dead = !st && isDead(d.id);
        // Shades stay neutral: open/closed isn't "on" (the title says which).
        b.classList.toggle('on', on && !dead && d.kind !== 'shade');
        b.classList.toggle('dead', dead);
        b.classList.toggle('pending', !st && pending(d.id));
        var dim = d.kind === 'light' && on && s.dimmable && s.brightness != null;
        b.classList.toggle('dim', !!dim);
        var lvl = b.querySelector('.dcp-ring .lvl');
        if (lvl) lvl.setAttribute('stroke-dasharray', (dim ? s.brightness : 0) + ' 100');
        if (st) return;
        var what = d.label + ': ' + stateText(d);
        b.setAttribute('aria-label', what);
        b.title = what;
    }

    function stateText(d) {
        var s = states[d.id];
        if (!s || !s.state) return haDown ? 'Not responding right now' : 'Checking…';
        if (s.state === 'unknown') return 'State unknown';
        if (s.state === 'missing' || s.state === 'unavailable' || s.state === 'offline') return 'Not responding right now';
        if (s.state === 'needs_permission') return 'Needs permission';
        if (d.kind === 'shade') {
            if (s.position != null) return shadePosText(s.position);
            return { open: 'Up', closed: 'Down', opening: 'Going up', closing: 'Going down' }[s.state] || s.state;
        }
        if (s.state === 'on') {
            if (d.kind === 'light' && s.brightness != null) return 'On · ' + s.brightness + '%';
            // A heater a guest turned on: "On until 8:25 PM" (the server's wording).
            return s.until || 'On';
        }
        return s.state === 'off' ? 'Off' : s.state;
    }

    function shadePosText(p) {
        return p >= 95 ? 'Up' : p <= 5 ? 'Down' : p + '% open';
    }

    // ── layout: fit, pins, names ───────────────────────────────────────

    var INSET = 16;           // the drawing's margin inside the stage (CSS .dcp-svg inset)

    // Size the plan's card to the drawing, so it fills its panel at any width
    // (wide screens only; the phone stage takes its height from the aspect).
    function fitStage() {
        if (!floorView || PHONE.matches) {
            ui.stage.style.width = ui.stage.style.height = '';
            return;
        }
        var cw = ui.cell.clientWidth, ch = ui.cell.clientHeight;
        if (!cw || !ch) return;
        var a = floorView.w / floorView.h;
        var w = cw, h = (cw - 2 * INSET) / a + 2 * INSET;
        if (h > ch) { h = ch; w = (ch - 2 * INSET) * a + 2 * INSET; }
        ui.stage.style.width = Math.round(w) + 'px';
        ui.stage.style.height = Math.round(h) + 'px';
    }

    function toScreen() {
        var r = ui.layer.getBoundingClientRect();
        var sc = Math.min(r.width / view.w, r.height / view.h);
        var ox = (r.width - view.w * sc) / 2, oy = (r.height - view.h * sc) / 2;
        // Mirrored: x and/or y flip about the view's middle (the same flips
        // as the drawing's), both ways, so plan points and taps stay paired.
        var same = function (n) { return n; };
        var mx = mirror.h ? function (x) { return 2 * view.minX + view.w - x; } : same;
        var my = mirror.v ? function (y) { return 2 * view.minY + view.h - y; } : same;
        return {
            sc: sc, rect: r,
            x: function (x) { return ox + (mx(x) - view.minX) * sc; },
            y: function (y) { return oy + (my(y) - view.minY) * sc; },
            px: function (sx) { return mx((sx - ox) / sc + view.minX); },
            py: function (sy) { return my((sy - oy) / sc + view.minY); }
        };
    }

    function btnSize() {
        var bs = ui.layer.querySelectorAll('.dcp-btn[data-device]');
        for (var i = 0; i < bs.length; i++) if (bs[i].offsetWidth) return bs[i].offsetWidth;
        return 56;
    }

    var LOOSE_HIT = 48;       // a loose phone dot's hit box (CSS .dcp-btn.dot.loose::before)
    function overlap(a, b) {
        var w = Math.min(a.r, b.r) - Math.max(a.l, b.l), h = Math.min(a.b, b.b) - Math.max(a.t, b.t);
        return w > 0 && h > 0 ? w * h : 0;
    }

    // Put each room name where no pin (or other name) covers it, inside its room.
    function placeNames(T, pinBoxes) {
        var taken = pinBoxes.slice();
        ui.names.querySelectorAll('.dcp-room-name').forEach(function (n) {
            var r = n._room;
            n.hidden = false;
            var w = n.offsetWidth, h = n.offsetHeight;
            var cx = T.x(r.at.x), cy = T.y(r.at.y), s = btnSize();
            var dy1 = s / 2 + h / 2 + 6, dy2 = s + h + 10, dx1 = w / 2 + s / 2 + 8;
            var tries = [[0, 0], [0, -dy1], [0, dy1], [0, -dy2], [0, dy2], [-dx1, 0], [dx1, 0],
                [-dx1, -dy1], [dx1, -dy1], [-dx1, dy1], [dx1, dy1]];
            var best = null;
            tries.forEach(function (t, k) {
                var x = cx + t[0], y = cy + t[1];
                var box = { l: x - w / 2, r: x + w / 2, t: y - h / 2, b: y + h / 2 };
                var cost = 0;
                taken.forEach(function (o) { cost += overlap(box, o); });
                var hit = cost, out = 0;
                // The whole name stays inside its room, clear of the walls.
                [[box.l, box.t], [box.r, box.t], [box.l, box.b], [box.r, box.b]].forEach(function (c) {
                    if (!inside({ x: T.px(c[0]), y: T.py(c[1]) }, r.pts)) { cost += w * h * 2; out++; }
                });
                // Corners inside but a wall across it (an L-shaped room).
                // (Mirrored, the box's left edge is the plan's larger x, and
                // flipped top to bottom, its top is the plan's larger y.)
                var pl = T.px(box.l), pr = T.px(box.r), pt = T.py(box.t), pb = T.py(box.b);
                if (!out && !rectInside({ l: Math.min(pl, pr), r: Math.max(pl, pr), t: Math.min(pt, pb), b: Math.max(pt, pb) }, r.pts)) {
                    cost += w * h * 2; out++;
                }
                if (box.l < 0 || box.t < 0 || box.r > T.rect.width || box.b > T.rect.height) cost += w * h * 100;
                cost += k * 0.01;   // prefer the room's middle when it's clear
                if (!best || cost < best.cost) best = { cost: cost, hit: hit, out: out, x: x, y: y, box: box };
            });
            // A name that can't sit clear (a small room on a phone) is left out
            // rather than drawn over a pin or another name. So is one that
            // fits nowhere inside its room (a name wider than the room): drawn
            // anyway it lands on the next room and hides that room's name.
            n.hidden = best.hit >= 1 || best.out > 0;
            n.style.left = best.x + 'px';
            n.style.top = best.y + 'px';
            if (!n.hidden) taken.push(best.box);
        });
    }

    function layout() {
        fitStage();
        if (!view) return;
        var T = toScreen();
        var size = btnSize();
        var overview = PHONE.matches && !zoomRoom;
        var anchorDevs = openPanel && openPanel.anchor && openPanel.anchor._devices;
        ui.layer.querySelectorAll('.dcp-cluster').forEach(function (c) { c.remove(); });
        var items = [];
        ui.layer.querySelectorAll('.dcp-btn, .dcp-here').forEach(function (b) {
            var p = b._pos;
            b.style.display = '';
            items.push({ el: b, sx: T.x(p.x), sy: T.y(p.y), pin: b.classList.contains('dcp-btn') });
        });
        // Kept inside the card (the stage), in layer coordinates.
        var st = ui.stage.getBoundingClientRect(), lr = T.rect;
        var bounds = { l: st.left - lr.left, t: st.top - lr.top, r: st.right - lr.left, b: st.bottom - lr.top };
        // A zoomed room shows only what is in its view: pins off screen (in
        // other rooms) are left out before the layout, so they are never
        // clamped to the edge or counted in a cluster.
        if (zoomRoom) {
            items = items.filter(function (i) {
                var shown = i.sx >= bounds.l && i.sx <= bounds.r && i.sy >= bounds.t && i.sy <= bounds.b;
                if (!shown) i.el.style.display = 'none';
                return shown;
            });
        }
        var pins = items.filter(function (i) { return i.pin; });
        // Phone overview: dots inside rooms take no taps (the room is the
        // target); they are obstacles a loose dot's hit area must stay off.
        // Dots outside every room, and every pin elsewhere, are tappable.
        var tappable = pins.filter(function (i) { return !overview || i.el.classList.contains('loose'); });
        var fixed = pins.filter(function (i) { return tappable.indexOf(i) < 0; })
            .map(function (i) { return { sx: i.sx, sy: i.sy, h: 0 }; });
        // A zoomed room's "Whole floor" button sits over the plan's corner:
        // no pin goes under it (mirrored, a room's pins can land there).
        if (!ui.back.hidden) {
            var bk = ui.back.getBoundingClientRect();
            if (bk.width) fixed.push({ sx: bk.left + bk.width / 2 - lr.left, sy: bk.top + bk.height / 2 - lr.top,
                hw: bk.width / 2, hh: bk.height / 2 });
        }
        tappable.forEach(function (i) { i.h = overview ? LOOSE_HIT / 2 : size / 2; });
        var units = arrange(tappable, fixed, bounds);
        units.forEach(function (u) {
            // One device drawn twice close together (a shade over two windows)
            // is one pin, not a cluster.
            var devs = [];
            u.members.forEach(function (i) { if (devs.indexOf(i.el.dataset.device) < 0) devs.push(i.el.dataset.device); });
            var lead = u.members[0];
            u.members.forEach(function (i) { if (i !== lead || devs.length > 1) i.el.style.display = 'none'; });
            if (devs.length > 1) {
                var c = makeCluster(devs, overview);
                c._pos = lead.el._pos;
                ui.layer.appendChild(c);
                lead = { el: c };
                if (anchorDevs && anchorDevs.join() === devs.join()) { openPanel.anchor = c; c.classList.add('selected'); }
            }
            lead.el.style.left = u.sx + 'px';
            lead.el.style.top = u.sy + 'px';
            lead.box = { l: u.sx - u.h, r: u.sx + u.h, t: u.sy - u.h, b: u.sy + u.h };
            lead.done = true;
            u.lead = lead;
        });
        var boxes = [];
        // A moved shade's line ends where its button was laid out, not where
        // it was saved: the layout can nudge it off a neighbour (or fold it
        // into a cluster). Back to plan units; the line's group does the flip.
        var leadAt = {};
        units.forEach(function (u) {
            u.members.forEach(function (i) {
                var op = i.el._pos && i.el._pos.opening;
                if (op != null) leadAt[op] = { x: T.px(u.sx), y: T.py(u.sy) };
            });
        });
        ui.svg.querySelectorAll('line.dcp-leader').forEach(function (l) {
            var at = leadAt[l.getAttribute('data-opening')];
            if (!at) return;
            l.setAttribute('x2', at.x);
            l.setAttribute('y2', at.y);
        });
        items.forEach(function (i) {
            if (i.pin && tappable.indexOf(i) >= 0) return;   // placed above
            i.el.style.left = i.sx + 'px';
            i.el.style.top = i.sy + 'px';
            if (i.pin) boxes.push({ l: i.sx - 7, r: i.sx + 7, t: i.sy - 7, b: i.sy + 7 });
            else boxes.push({ l: i.sx - i.el.offsetWidth / 2, r: i.sx + i.el.offsetWidth / 2, t: i.sy - 12, b: i.sy + i.el.offsetHeight });
        });
        units.forEach(function (u) {
            var b = u.lead.box;
            boxes.push(overview ? b : { l: b.l - 4, r: b.r + 4, t: b.t - 4, b: b.b + 4 });
        });
        placeNames(T, boxes);
        if (openPanel) placePanel();
    }

    // Several devices that can't be drawn apart: one pin with a count. A tap
    // opens a picker; it never switches anything itself.
    function makeCluster(ids, overview) {
        var c = el('button', 'dcp-btn dcp-cluster round' + (overview ? ' dot loose' : ''));
        c.type = 'button';
        c._devices = ids;
        c.appendChild(el('span', 'dcp-cluster-n', String(ids.length)));
        c.addEventListener('click', function (e) {
            e.stopPropagation();
            openPicker(c);
        });
        paintCluster(c);
        return c;
    }

    function paintCluster(c) {
        var ds = c._devices.map(function (id) { return devById[id]; }).filter(Boolean);
        var on = ds.filter(function (d) { return d.kind !== 'shade' && isOn(d.id); }).length;
        c.classList.toggle('on', on > 0);
        c.classList.toggle('pending', !on && ds.some(function (d) { return pending(d.id); }));
        var what = ds.length + ' devices here: ' + ds.map(function (d) { return d.label; }).join(', ') +
            (on ? ' (' + on + ' on)' : '');
        c.setAttribute('aria-label', what);
        c.title = what;
    }
    // ── phone: tap a room to zoom ──────────────────────────────────────

    function roomAtClient(cx, cy) {
        if (!view) return null;
        var T = toScreen();
        var p = { x: T.px(cx - T.rect.left), y: T.py(cy - T.rect.top) };
        for (var i = 0; i < rooms.length; i++) if (inside(p, rooms[i].pts)) return rooms[i];
        return null;
    }

    // The room's bounds with a margin, widened to the stage's shape.
    function zoomView(r) {
        var xs = r.pts.map(function (p) { return p.x; }), ys = r.pts.map(function (p) { return p.y; });
        var minX = Math.min.apply(null, xs), maxX = Math.max.apply(null, xs);
        var minY = Math.min.apply(null, ys), maxY = Math.max.apply(null, ys);
        var m = Math.max(maxX - minX, maxY - minY) * 0.15 + 24;
        var w = maxX - minX + 2 * m, h = maxY - minY + 2 * m;
        // The stage takes the room's shape (within reason), so a zoomed
        // room fills the phone's width and gets taller, as in the mockup.
        var a = Math.max(0.65, Math.min(1, w / h));
        if (w / h < a) w = h * a; else h = w / a;
        var cx = (minX + maxX) / 2, cy = (minY + maxY) / 2;
        return { minX: cx - w / 2, minY: cy - h / 2, w: w, h: h };
    }

    function zoomTo(r) {
        zoomRoom = r;
        closePanel();
        drawFloor();
        renderButtons();
    }

    function repaint() {
        root.querySelectorAll('.dcp-btn[data-device]').forEach(function (b) {
            var d = devById[b.dataset.device];
            if (d) paintButton(b, d);
        });
        document.querySelectorAll('.dcp-sheet .dcp-btn[data-device]').forEach(function (b) {
            var d = devById[b.dataset.device];
            if (d) paintButton(b, d);
        });
        ui.layer.querySelectorAll('.dcp-cluster').forEach(paintCluster);
        renderSegments();
        renderSummary();
        paintLegend();
        updateBadge();
        // A slider under a finger stays mounted: rebuilding the panel would
        // drop the track holding the pointer, and the drag would end with no
        // command. The panel is rebuilt when the finger lifts (act repaints).
        // A rebuilt panel is placed (and its slider fitted) again.
        // Nor while a cover button is under a finger or key: the click must
        // land on the button that was pressed. Only its value line follows.
        if (openPanel && gesture) {
            panelStale = true;
            var v = openPanel.el.querySelector('.dcp-panel-value');
            if (v && openPanel.device.kind === 'shade') v.textContent = stateText(openPanel.device);
        } else if (openPanel && !(held && openPanel.el.contains(held))) { fillPanel(); placePanel(); }
    }
    var held = null;          // the panel slider being dragged, if any

    // With a plan the Lights tab shows no count (bdh-ux: one count only).
    // The summary's "N lights on, <floor>" is the count; a whole-house badge
    // next to it disagreed whenever another floor had a light on.
    function updateBadge() {
        var badge = document.getElementById('tabcount-lights');
        if (badge) badge.hidden = true;
    }

    // ── tap, panel and actions ─────────────────────────────────────────

    function tap(d, b) {
        if (isDead(d.id) || (haDown && !states[d.id])) {
            toast(d.label + ': ' + stateText(d).replace(/^./, function (c) { return c.toLowerCase(); }));
            return;
        }
        var s = states[d.id] || {};
        if (d.kind === 'shade' || pending(d.id)) return showPanel(d, b);
        if (d.kind === 'light') {
            if (!isOn(d.id)) {
                act(d, 'on', null);
                if (s.dimmable) showPanel(d, b);
                return;
            }
            if (s.dimmable) return showPanel(d, b);
            return act(d, 'off', null);
        }
        act(d, isOn(d.id) ? 'off' : 'on', null);
    }

    function showPanel(d, b) {
        closePanel();
        var p = el('div', 'dcp-panel');
        p.setAttribute('role', 'dialog');
        p.addEventListener('click', function (e) { e.stopPropagation(); });
        openPanel = { device: d, el: p, anchor: b };
        b.classList.add('selected');
        (b.closest('.dcp-sheet') || ui.stage).appendChild(p);
        fillPanel();
        placePanel();
    }

    function fillPanel() {
        var d = openPanel.device, p = openPanel.el, s = states[d.id] || {};
        // A rebuilt panel keeps the keyboard where it was (the same action's button).
        var f = document.activeElement, focusAction = f && p.contains(f) && f.dataset ? f.dataset.action : null;
        p.textContent = '';
        p.classList.toggle('dcp-panel-cover', d.kind === 'shade');
        p.appendChild(el('span', 'dcp-panel-arrow'));
        p.appendChild(el('div', 'dcp-panel-name', d.label));
        if (d.kind === 'shade') {
            p.appendChild(el('div', 'dcp-panel-value', stateText(d)));
            // A shade that reports it can be positioned gets the light's
            // slider (0 = down, 100 = up) above Up / Stop / Down.
            if (s.positionable && !pending(d.id) && !isDead(d.id)) {
                var at = s.position != null ? s.position : (isOn(d.id) ? 100 : 0);
                addSlider(p, d, at, { label: 'Position', min: 0, action: 'set_position', text: shadePosText,
                    top: 'Fully open', bottom: 'Closed' });
            }
            [['Up', 'open'], ['Stop', 'stop'], ['Down', 'close']].forEach(function (x) {
                var b = coverButton(d, x[0], x[1]);
                p.appendChild(b);
                if (focusAction === x[1]) b.focus();
            });
            return;
        }
        if (pending(d.id) || isDead(d.id)) {
            // No on/off action until the state is known (fillPanel runs
            // again when it arrives).
            p.appendChild(el('div', 'dcp-panel-value dcp-panel-wait', stateText(d)));
            return;
        }
        var on = isOn(d.id), pct = on ? (s.brightness != null ? s.brightness : 100) : 0;
        var dimmable = d.kind === 'light' && s.dimmable;
        if (!dimmable) {
            // A fan, heater or plain switch (opened from a phone dot): on/off only.
            // A heater on a guest's auto-off says when it goes off.
            p.appendChild(el('div', 'dcp-panel-value', on ? (s.until || 'On') : 'Off'));
            var sw = el('button', 'dcp-panel-btn', on ? 'Turn off' : 'Turn on');
            sw.type = 'button';
            sw.addEventListener('click', function () { act(d, on ? 'off' : 'on', null); });
            p.appendChild(sw);
            return;
        }
        p.appendChild(el('div', 'dcp-panel-value', on ? pct + '%' : 'Off'));
        addSlider(p, d, pct, BRIGHTNESS);
        var off = el('button', 'dcp-panel-btn', on ? 'Turn off' : 'Turn on');
        off.type = 'button';
        off.addEventListener('click', function () {
            act(d, on ? 'off' : 'on', null);
            if (on) closePanel();
        });
        p.appendChild(off);
    }

    // The panel's slider: a light's brightness, or a shade's position.
    var BRIGHTNESS = { label: 'Brightness', min: 1, action: 'on', text: function (v) { return v + '%'; } };
    function addSlider(p, d, pct, o) {
        var track = el('div', 'dcp-slider');
        track.setAttribute('role', 'slider');
        track.setAttribute('aria-label', o.label);
        track.setAttribute('aria-valuemin', String(o.min));
        track.setAttribute('aria-valuemax', '100');
        track.setAttribute('aria-valuenow', String(pct));
        track.tabIndex = 0;
        var fill = el('div', 'dcp-slider-fill');
        fill.style.height = pct + '%';
        track.appendChild(fill);
        if (o.top) {
            // The ends named outside the track, so its touch area keeps its size.
            p.appendChild(el('div', 'dcp-slider-end', o.top));
            p.appendChild(track);
            p.appendChild(el('div', 'dcp-slider-end', o.bottom));
        } else p.appendChild(track);
        wireSlider(track, fill, d, o);
    }

    function wireSlider(track, fill, d, o) {
        var dragging = false, last = null;
        function clamp(v) { return Math.max(o.min, Math.min(100, v)); }
        function valueAt(ev) {
            var r = track.getBoundingClientRect();
            return clamp(Math.round(((r.bottom - ev.clientY) / r.height) * 100));
        }
        function show(v) {
            fill.style.height = v + '%';
            track.setAttribute('aria-valuenow', String(v));
            var val = openPanel && openPanel.el.querySelector('.dcp-panel-value');
            if (val) val.textContent = o.text(v);
        }
        track.addEventListener('pointerdown', function (ev) {
            dragging = true;
            held = track;
            track.setPointerCapture(ev.pointerId);
            busy[d.id] = Date.now() + 60000;
            busyOwner[d.id] = ++pressSeq;   // the drag's hold: no older request's answer clears it
            last = valueAt(ev);
            show(last);
        });
        track.addEventListener('pointermove', function (ev) {
            if (!dragging) return;
            last = valueAt(ev);
            show(last);
        });
        function end() {
            if (!dragging) return;
            dragging = false;
            if (held === track) held = null;
            if (last != null) act(d, o.action, last);
        }
        track.addEventListener('pointerup', end);
        track.addEventListener('pointercancel', end);
        // The panel closed under the finger (another pin, a new plan): no
        // command, and nothing left holding the panel open.
        track.addEventListener('lostpointercapture', function () {
            if (!track.isConnected) { dragging = false; if (held === track) held = null; }
        });
        track.addEventListener('keydown', function (ev) {
            var cur = parseInt(track.getAttribute('aria-valuenow'), 10) || 0;
            var step = { ArrowUp: 10, ArrowRight: 10, ArrowDown: -10, ArrowLeft: -10 }[ev.key];
            if (!step) return;
            ev.preventDefault();
            var v = clamp(cur + step);
            show(v);
            act(d, o.action, v);
        });
    }

    // Beside the pin, on the side that covers fewer other pins, with a
    // pointer at the pin. The phone puts it across the bottom of the plan.
    function placePanel() {
        var p = openPanel.el, b = openPanel.anchor;
        var host = p.parentNode.getBoundingClientRect(), br = b.getBoundingClientRect();
        // A short plan (a wide, shallow house) can't fit a slider panel's
        // full height: the slider gives up height (never under 120 px)
        // rather than the panel running off the plan.
        var track = p.querySelector('.dcp-slider');
        if (track && track !== held && p.parentNode === ui.stage) {
            track.style.height = '';
            var over = p.offsetHeight - (host.height - 16);
            if (over > 0) track.style.height = Math.max(120, track.offsetHeight - over) + 'px';
        }
        var pw = p.offsetWidth, ph = p.offsetHeight, gap = 16;
        var bx = br.left - host.left + br.width / 2, by = br.top - host.top + br.height / 2;
        var arrow = p.querySelector('.dcp-panel-arrow');
        var others = [];
        if (p.parentNode === ui.stage) {
            ui.layer.querySelectorAll('.dcp-btn').forEach(function (o) {
                if (o === b) return;
                var r = o.getBoundingClientRect();
                others.push({ l: r.left - host.left, r: r.right - host.left, t: r.top - host.top, b: r.bottom - host.top });
            });
        }
        function clampY(y) { return Math.max(8, Math.min(host.height - ph - 8, y)); }
        function clampX(x) { return Math.max(8, Math.min(host.width - pw - 8, x)); }
        var cands = [
            { side: 'right', x: br.right - host.left + gap, y: clampY(by - ph / 2) },
            { side: 'left', x: br.left - host.left - pw - gap, y: clampY(by - ph / 2) },
            { side: 'below', x: clampX(bx - pw / 2), y: br.bottom - host.top + gap },
            { side: 'above', x: clampX(bx - pw / 2), y: br.top - host.top - ph - gap }
        ];
        var best = null;
        cands.forEach(function (c, k) {
            var box = { l: c.x, r: c.x + pw, t: c.y, b: c.y + ph };
            var out = Math.max(0, 8 - box.l) + Math.max(0, box.r - (host.width - 8)) +
                Math.max(0, 8 - box.t) + Math.max(0, box.b - (host.height - 8));
            var cost = out * 1000 + k * 0.5;
            others.forEach(function (o) { if (overlap(box, o)) cost += 100; });
            if (!best || cost < best.cost) best = { cost: cost, c: c };
        });
        var c = best.c;
        p.style.left = c.x + 'px';
        p.style.top = c.y + 'px';
        p.dataset.side = c.side;
        if (arrow) {
            if (c.side === 'right' || c.side === 'left') {
                arrow.style.top = Math.max(18, Math.min(ph - 18, by - c.y)) + 'px';
                arrow.style.left = '';
            } else {
                arrow.style.left = Math.max(18, Math.min(pw - 18, bx - c.x)) + 'px';
                arrow.style.top = '';
            }
        }
    }

    // Open sheets (the picker, More controls) hold the devices they were
    // drawn from; a new plan closes them all.
    var sheets = [];
    function trackSheet(done) {
        sheets.push(done);
        return function () {
            var i = sheets.indexOf(done);
            if (i >= 0) sheets.splice(i, 1);
            done();
        };
    }
    function closeSheets() {
        sheets.splice(0).forEach(function (done) { done(); });
    }

    function closePanel() {
        held = null;
        gesture = null;
        panelStale = false;
        if (!openPanel) return;
        openPanel.anchor.classList.remove('selected');
        openPanel.el.remove();
        openPanel = null;
    }

    // ── cover Up / Stop / Down: every press answers (#80) ──────────────
    //
    // The pressed button fills blue at once and stays blue until the hub
    // answers, then shows green "Sent" (HA took the command; these screens
    // can't say whether they moved), red "Not sent" (refused before
    // anything was sent) or amber "Not confirmed" (no answer in time, or an
    // answer that doesn't say: HA may have got it). The look lives in
    // `presses`, not on the element, so a redraw draws it again. Stop and
    // the other button stay live, and the latest press owns the feedback.

    var PRESS_LOOK = {
        sent: { text: 'Sent', d: 'M5 12.5l4.5 4.5L19 7.5' },
        notsent: { text: 'Not sent', d: 'M6.5 6.5l11 11M17.5 6.5l-11 11' },
        unconfirmed: { text: 'Not confirmed', d: 'M12 5v9M12 18.6v.4' }
    };

    function inFlight(id, action) {
        var c = presses[id];
        return !!c && c.phase === 'pressed' && c.action === action;
    }

    function coverButton(d, label, action) {
        var b = el('button', 'dcp-panel-btn dcp-cmd');
        b.type = 'button';
        b.dataset.action = action;
        // The name stays "Up" / "Stop" / "Down" whatever the face says.
        b.setAttribute('aria-label', label);
        b._label = label;
        b.appendChild(el('span', 'dcp-cmd-face'));
        paintCover(b, d.id);
        wireCover(b, d, action);
        return b;
    }

    function paintCover(b, id) {
        var action = b.dataset.action, c = presses[id];
        var phase = c && c.action === action ? c.phase : '';
        if (gesture && gesture.btn === b) phase = 'pressed';
        var face = b.firstChild, look = PRESS_LOOK[phase];
        face.textContent = '';
        if (look) {
            var ic = svg('svg', { viewBox: '0 0 24 24', width: 18, height: 18, 'aria-hidden': 'true',
                fill: 'none', stroke: '#fff', 'stroke-width': 3, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }, face);
            svg('path', { d: look.d }, ic);
            face.appendChild(el('span', '', look.text));
        } else face.appendChild(el('span', '', b._label));
        if (phase) b.dataset.phase = phase; else delete b.dataset.phase;
        b.setAttribute('aria-busy', phase === 'pressed' ? 'true' : 'false');
    }

    // A press that never became a click (cancelled, released off the
    // button, Space abandoned by Tab or Escape): nothing is sent, the
    // button draws its committed look again and the held redraw runs.
    function endGesture() {
        var g = gesture;
        gesture = null;
        if (!g) return;
        if (panelStale && openPanel) { panelStale = false; fillPanel(); placePanel(); }
        else if (g.btn.isConnected) paintCover(g.btn, g.id);
    }

    function wireCover(b, d, action) {
        function start(pointerId) {
            if (inFlight(d.id, action)) return;   // already blue: a repeat does nothing
            if (gesture && gesture.btn !== b) endGesture();
            gesture = { id: d.id, action: action, btn: b, pointerId: pointerId };
            paintCover(b, d.id);
        }
        b.addEventListener('pointerdown', function (ev) {
            if (ev.pointerType === 'mouse' && ev.button !== 0) return;
            if (ev.isPrimary === false) return;   // a second finger is no press
            b._reject = null;
            start(ev.pointerId);
        });
        b.addEventListener('keydown', function (ev) {
            if (ev.key !== 'Enter' && ev.key !== ' ') return;
            // A held Enter repeats its native click: only the first counts.
            if (ev.repeat) { if (ev.key === 'Enter') ev.preventDefault(); return; }
            start(null);
        });
        b.addEventListener('blur', function () {
            // Space held, then Tab away: the browser sends no click.
            if (gesture && gesture.btn === b && gesture.pointerId == null) endGesture();
        });
        b.addEventListener('click', function (ev) {
            if (b._reject != null && ev.pointerId === b._reject) { b._reject = null; return; }
            var mine = gesture && gesture.btn === b;
            if (gesture && !mine) endGesture();
            gesture = null;
            if (inFlight(d.id, action)) {
                if (panelStale && openPanel) { panelStale = false; fillPanel(); placePanel(); }
                return;
            }
            pressCover(d, action);
        });
    }

    // A press's pointer lifting anywhere (a mouse lifts wherever it is; a
    // touch is captured by the button). Off the button it is no press: the
    // redraw lock goes, and a click that pointer still makes is refused.
    function onPointerEnd(ev) {
        var g = gesture;
        if (!g || g.pointerId == null || g.pointerId !== ev.pointerId) return;
        var b = g.btn, r = b.getBoundingClientRect();
        var off = ev.type === 'pointercancel' || ev.clientX < r.left || ev.clientX > r.right ||
            ev.clientY < r.top || ev.clientY > r.bottom;
        if (!off) {
            // The click normally follows at once; if none comes (a second
            // finger spoiled the tap), the press ends anyway, so polls redraw
            // again. A click that is only late still sends (see click).
            setTimeout(function () { if (gesture === g) endGesture(); }, 400);
            return;
        }
        b._reject = ev.pointerId;
        setTimeout(function () { if (b._reject === ev.pointerId) b._reject = null; }, 0);
        endGesture();
    }

    function pressCover(d, action) {
        var asked = plan;
        var c = { token: ++pressSeq, action: action, phase: 'pressed' };
        presses[d.id] = c;
        busy[d.id] = Date.now() + 4000;
        busyOwner[d.id] = c.token;
        panelStale = false;
        repaint();
        function release() {
            // Only this press's hold: a newer press's, or a slider drag's, stays.
            if (busyOwner[d.id] === c.token) { busy[d.id] = 0; delete busyOwner[d.id]; }
        }
        // Each request keeps its own deadline, even once a newer press owns
        // the button; a reply after it is ignored (it said "Not confirmed").
        var ctl = window.AbortController ? new AbortController() : null;
        var late = false;
        var deadline = setTimeout(function () {
            late = true;
            if (ctl) ctl.abort();
            if (dead || plan !== asked) return;
            release();
            settle(d, c, 'unconfirmed');
            fetchStates();
        }, PRESS_MS.no_reply);
        post(URLS.action, { device_id: d.id, plan_revision: d._rev, action: action, value: null }, ctl && ctl.signal)
            .then(function (j) {
                clearTimeout(deadline);
                if (late || dead || plan !== asked) return;
                if (j._status === 409 && j.stale) {
                    // The plan changed: it reloads (closing the panel), one toast.
                    if (presses[d.id] === c) delete presses[d.id];
                    toast('Plan updated, try again');
                    return loadPlan();
                }
                if (j.ok) {
                    settle(d, c, 'sent');
                    setTimeout(function () {
                        if (dead || plan !== asked) return;
                        release();
                        fetchStates();
                    }, 2500);
                    return;
                }
                // Refused before anything was sent (the plan route's checks,
                // a reason, CSRF): red. A server error may come after HA got
                // the command: amber, and read it back. Never retried.
                var refused = !!j.reason || (j._status >= 400 && j._status < 500);
                release();
                settle(d, c, refused ? 'notsent' : 'unconfirmed');
                if (!refused) fetchStates();
            })
            .catch(function () {
                // The reply was lost (the network dropped, even if the phone is
                // offline now): the hub may have sent it.
                clearTimeout(deadline);
                if (late || dead || plan !== asked) return;
                release();
                settle(d, c, 'unconfirmed');
                fetchStates();
            });
    }

    // A screen reader's "Sent": one polite status line, kept on the page and
    // off the screen. speak() makes a repeat of the same words read again.
    var live;   // (no "= null": buildShell may have made it already)
    function liveRegion() {
        if (!live || !root.contains(live)) {
            live = el('div', 'dcp-sr');
            live.setAttribute('role', 'status');
            live.setAttribute('aria-live', 'polite');
            live.setAttribute('aria-atomic', 'true');
            root.appendChild(live);
        }
        return live;
    }
    function announce(msg) {
        speak(liveRegion(), msg);
    }

    function settle(d, c, phase) {
        if (dead || presses[d.id] !== c) return;   // a newer press owns the button
        c.phase = phase;
        repaint();
        // Each result is read out once: Sent here, the other two by their toast.
        if (phase === 'sent') announce(d.label + ': ' + ({ open: 'Up', stop: 'Stop', close: 'Down' }[c.action] || '') + ' sent');
        else if (phase === 'notsent') toast('Not sent: ' + d.label + '. Try again.');
        else if (phase === 'unconfirmed') toast('No reply about ' + d.label + '. Look outside to check.');
        setTimeout(function () {
            if (dead || presses[d.id] !== c) return;
            delete presses[d.id];
            repaint();
        }, phase === 'sent' ? PRESS_MS.sent : PRESS_MS.result);
    }

    function act(d, action, value) {
        var prev = states[d.id] ? JSON.parse(JSON.stringify(states[d.id])) : null;
        var s = states[d.id] = states[d.id] || {};
        delete s.off_at;   // the server says when (and if) it goes off again
        delete s.until;
        if (action === 'on') { s.state = 'on'; if (value != null) s.brightness = value; }
        else if (action === 'off') s.state = 'off';
        else if (action === 'set_position') s.position = value;
        busy[d.id] = Date.now() + 4000;
        // This request's hold: a newer one (a cover button, another drag)
        // takes it over, and then this one's answer neither clears it nor
        // rolls the reading back.
        var mine = busyOwner[d.id] = ++pressSeq;
        function owned() { return busyOwner[d.id] === mine; }
        function release() { if (owned()) { busy[d.id] = 0; delete busyOwner[d.id]; } }
        repaint();
        // Always the revision this device was drawn from, never the current
        // one: a sheet left open across a plan change gets a 409, not a
        // command to whatever the device ID is bound to now.
        var asked = plan;
        return post(URLS.action, { device_id: d.id, plan_revision: d._rev, action: action, value: value })
            .then(function (j) {
                // Another plan loaded meanwhile (or the view is gone): its cache isn't ours to touch.
                if (dead || plan !== asked) return;
                if (j._status === 409 && j.stale) {
                    toast('Plan updated, try again');
                    return loadPlan();
                }
                if (!j.ok) {
                    if (j.on) {
                        // On after all, its auto-off unsaved: show it on, with the
                        // off time still pending if sent (the toast says why).
                        s.state = 'on';
                        if (j.until) {
                            s.off_at = j.off_at;
                            s.until = j.until;
                        } else {
                            delete s.off_at;
                            delete s.until;
                        }
                    } else if (owned()) {
                        if (prev) states[d.id] = prev; else delete states[d.id];
                    }
                    release();
                    repaint();
                    toast(d.label + ': ' + (j.error || 'not responding right now').replace(/^./, function (c) { return c.toLowerCase(); }));
                    return;
                }
                if (j.until) {
                    // A deck heater a guest turned on: say when it goes off.
                    s.off_at = j.off_at;
                    s.until = j.until;
                    repaint();
                    toast(d.label + ': ' + lcFirst(j.until));
                }
                setTimeout(function () {
                    if (dead || !owned()) return;   // a newer command's hold and read stand
                    release();
                    fetchStates();
                }, 2500);
            })
            .catch(function () {
                if (dead || plan !== asked) return;
                if (prev && owned()) states[d.id] = prev;
                release();
                repaint();
                toast(d.label + ': not responding right now');
            });
    }

    // ── side panel: summary, floor off, more controls ──────────────────

    function renderSummary() {
        var c = ui.summary;
        c.textContent = '';
        if (!floorId) return;
        var name = floorName(floorId);
        var on = lightsOnFloor(floorId);
        var waiting = function (fid, inFloorOffOnly) {
            return plan.devices.some(function (d) {
                return d.kind === 'light' && d.floor === fid && pending(d.id) &&
                    (inFloorOffOnly == null || d.in_floor_off === inFloorOffOnly);
            });
        };
        var head = el('div', 'dcp-sum-head');
        var dot = el('span', 'dcp-sum-dot' + (on.length ? ' on' : ''));
        head.appendChild(dot);
        // Unknown isn't off: no "All lights off" until every light is known.
        head.appendChild(el('span', '', on.length ? on.length + (on.length === 1 ? ' light on, ' : ' lights on, ') + lc(name)
            : waiting(floorId) ? (haDown ? 'Lights not responding, ' : 'Checking lights, ') + lc(name) + (haDown ? '' : '…')
            : 'All lights off, ' + lc(name)));
        c.appendChild(head);
        var others = floorsOf(group).filter(function (f) { return f.id !== floorId; });
        if (others.length) {
            c.appendChild(el('div', 'dcp-sum-sub', 'Other floors: ' + others.map(function (f) {
                var n = lightsOnFloor(f.id).length;
                return lc(f.name).replace(/ floor$/, '') + ' ' + (!n && waiting(f.id) ? '…' : n);
            }).join(' · ')));
        }
        var targets = plan.devices.filter(function (d) { return d.kind === 'light' && d.floor === floorId && d.in_floor_off; });
        if (targets.length) {
            var btn = el('button', 'dcp-floor-off', 'Turn off ' + lc(name) + ' lights');
            btn.type = 'button';
            // The server reads each light before switching it off, so a light
            // whose state isn't known yet keeps the button available.
            btn.disabled = !lightsOnFloor(floorId, true).length && !waiting(floorId, true);
            var rev = plan.revision;   // the plan this button was drawn from
            btn.addEventListener('click', function () { floorOff(btn, rev); });
            c.appendChild(btn);
        }
        var left = plan.devices.filter(function (d) { return d.kind === 'light' && d.floor === floorId && !d.in_floor_off; });
        if (left.length) {
            var lOn = left.filter(function (d) { return isOn(d.id); }).length;
            var areas = [];
            left.forEach(function (d) {
                var a = areaOf(d);
                if (areas.indexOf(a) < 0) areas.push(a);
            });
            var shown = areas.slice(0, 3);
            if (areas.length > 3) shown.push((areas.length - 3) + ' more');
            var txt = joinAnd(shown.map(function (a, i) { return i ? lc(a) : a.charAt(0).toUpperCase() + lc(a).slice(1); })) +
                ' not included' + (lOn ? ' (' + lOn + ' on)' : '');
            c.appendChild(el('div', 'dcp-sum-sub', txt));
        }
        // A heater a guest turned on (any floor): a tap on the wall toggles it
        // with no panel, so this is where the time stays visible.
        plan.devices.forEach(function (d) {
            var s = states[d.id];
            if (s && s.state === 'on' && s.until) c.appendChild(el('div', 'dcp-sum-until', d.label + ' ' + lcFirst(s.until)));
        });
        if (haDown) c.appendChild(el('div', 'dcp-sum-warn', "Home Assistant isn't answering. Showing the last known state."));
        renderMoreRow();
    }

    function joinAnd(list) {
        if (list.length < 2) return list.join('');
        return list.slice(0, -1).join(', ') + ' and ' + list[list.length - 1];
    }

    // The room a device's pin is in (its "area"), or its own name.
    var roomCache = {};
    function roomsOn(fid) {
        if (roomCache[fid]) return roomCache[fid];
        var V = verticesById(), E = {};
        plan.edges.forEach(function (e) { E[e.id] = e; });
        return (roomCache[fid] = plan.rooms.filter(function (r) { return r.floor === fid && r.name; }).map(function (r) {
            return { name: r.name, pts: r.loop.map(function (st) {
                var e = E[st.edge];
                return e && V[st.reversed ? e.v2 : e.v1];
            }) };
        }).filter(function (r) { return r.pts.every(Boolean); }));
    }
    function areaOf(d) {
        var pin = plan.pins.filter(function (p) { return p.device === d.id && p.floor === d.floor; })[0];
        if (pin) {
            var hits = roomsOn(pin.floor).filter(function (r) { return inside(pin, r.pts); });
            if (hits.length) return hits[0].name;
        }
        return d.label;
    }

    function floorOff(btn, rev) {
        btn.disabled = true;
        btn.textContent = 'Turning off…';
        post(URLS.floorOff, { floor_id: floorId, plan_revision: rev }).then(function (j) {
            if (dead) return;
            if (j._status === 409 && j.stale) { toast('Plan updated, try again'); return loadPlan(); }
            if (j.failed && j.failed.length) toast("Couldn't turn off: " + j.failed.join(', '));
            else if (j.skipped && j.skipped.length) toast('Not responding right now: ' + j.skipped.join(', '));
            fetchStates();
        }).catch(function () {
            toast('Not responding right now');
        }).then(function () { if (!dead) renderSummary(); });
    }

    function moreDevices() {
        return plan.devices.filter(function (d) { return d.in_more_controls; });
    }

    function renderMoreRow() {
        var list = moreDevices();
        ui.more.hidden = !list.length;
        ui.more.textContent = '';
        if (!list.length) return;
        var ic = el('span', 'dcp-more-ic');
        ic.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><path d="M5 7h14M5 12h14M5 17h9"/></svg>';
        ui.more.appendChild(ic);
        var t = el('span', 'dcp-more-text');
        t.appendChild(el('span', 'dcp-more-title', 'More controls'));
        t.appendChild(el('span', 'dcp-more-sub', 'Not on the plan'));
        ui.more.appendChild(t);
        var on = list.filter(function (d) { return isOn(d.id); }).length;
        ui.more.appendChild(el('span', 'dcp-more-count', String(list.length)));
        ui.more.appendChild(el('span', 'dcp-more-chev', '›'));
        ui.more.setAttribute('aria-label', 'More controls, ' + list.length + ' devices, ' + on + ' on');
    }

    function openMore() {
        closePanel();
        var back = el('div', 'dcp-sheet-back');
        var sh = el('div', 'dcp-sheet');
        sh.setAttribute('role', 'dialog');
        sh.setAttribute('aria-label', 'More controls');
        var head = el('div', 'dcp-sheet-head');
        head.appendChild(el('h2', 'dcp-sheet-title', 'More controls'));
        var close = el('button', 'dcp-sheet-close', 'Close');
        close.type = 'button';
        head.appendChild(close);
        sh.appendChild(head);
        sh.appendChild(el('p', 'dcp-sheet-sub', "Lights the admin added here because they aren't drawn on a floor."));
        var byFloor = {};
        moreDevices().forEach(function (d) {
            var k = d.floor ? floorName(d.floor) : 'Other';
            (byFloor[k] = byFloor[k] || []).push(d);
        });
        Object.keys(byFloor).forEach(function (k) {
            sh.appendChild(el('div', 'dcp-sheet-group', k.toUpperCase()));
            byFloor[k].forEach(function (d) {
                var row = el('div', 'dcp-sheet-row');
                var b = makeButton(d);
                row.appendChild(b);
                var tx = el('div', 'dcp-sheet-text');
                tx.appendChild(el('div', 'dcp-sheet-name', d.label));
                var st = el('div', 'dcp-sheet-state', stateText(d));
                st.dataset.stateFor = d.id;
                tx.appendChild(st);
                row.appendChild(tx);
                row.addEventListener('click', function (e) { if (e.target === row || tx.contains(e.target)) tap(d, b); });
                sh.appendChild(row);
            });
        });
        sh.appendChild(el('p', 'dcp-sheet-foot', "Tap a light to switch it. Tap a light that's on to dim it."));
        back.appendChild(sh);
        document.body.appendChild(back);
        var done = trackSheet(function () { closePanel(); back.remove(); document.removeEventListener('keydown', esc); });
        function esc(e) { if (e.key === 'Escape') done(); }
        close.addEventListener('click', done);
        back.addEventListener('click', function (e) { if (e.target === back) done(); });
        document.addEventListener('keydown', esc);
        close.focus();
    }

    // The cluster pin's picker: one 48 px+ row per device, with its icon and
    // state. Picking a row opens that device's sheet; nothing switches here.
    function openPicker(c) {
        closePanel();
        var ds = c._devices.map(function (id) { return devById[id]; }).filter(Boolean);
        var back = el('div', 'dcp-sheet-back');
        var sh = el('div', 'dcp-sheet dcp-picker');
        sh.setAttribute('role', 'dialog');
        sh.setAttribute('aria-label', ds.length + ' devices here');
        var head = el('div', 'dcp-sheet-head');
        head.appendChild(el('h2', 'dcp-sheet-title', ds.length + ' devices here'));
        var close = el('button', 'dcp-sheet-close', 'Close');
        close.type = 'button';
        head.appendChild(close);
        sh.appendChild(head);
        sh.appendChild(el('p', 'dcp-sheet-sub', 'These are too close together to tap one by one. Pick one.'));
        var done = trackSheet(function () { back.remove(); document.removeEventListener('keydown', esc); });
        function esc(e) { if (e.key === 'Escape') done(); }
        ds.forEach(function (d) {
            var row = el('button', 'dcp-sheet-row dcp-pick-row');
            row.type = 'button';
            row.dataset.pick = d.id;
            var ic = el('span', 'dcp-btn ' + (ROUND[d.kind] ? 'round' : 'square') + ' dcp-pick-ic');
            ic.dataset.device = d.id;
            ic.innerHTML = ICON.svg(d.icon || defaultIcon(d));
            paintButton(ic, d);
            ic.removeAttribute('title');
            ic.removeAttribute('aria-label');
            ic.setAttribute('aria-hidden', 'true');
            row.appendChild(ic);
            var tx = el('span', 'dcp-sheet-text');
            tx.appendChild(el('span', 'dcp-sheet-name', d.label));
            var st = el('span', 'dcp-sheet-state', stateText(d));
            st.dataset.stateFor = d.id;
            st.classList.toggle('dead', isDead(d.id));
            tx.appendChild(st);
            row.appendChild(tx);
            row.addEventListener('click', function () {
                done();
                if (isDead(d.id) || (haDown && !states[d.id])) {
                    toast(d.label + ': ' + stateText(d).replace(/^./, function (x) { return x.toLowerCase(); }));
                    return;
                }
                showPanel(d, c);
            });
            sh.appendChild(row);
        });
        back.appendChild(sh);
        document.body.appendChild(back);
        close.addEventListener('click', done);
        back.addEventListener('click', function (e) { if (e.target === back) done(); });
        document.addEventListener('keydown', esc);
        close.focus();
    }

    function refreshSheetStates() {
        document.querySelectorAll('.dcp-sheet-state[data-state-for]').forEach(function (s) {
            var d = devById[s.dataset.stateFor];
            if (!d) return;
            s.textContent = stateText(d);
            s.classList.toggle('dead', isDead(d.id));
        });
    }

    // ── data ───────────────────────────────────────────────────────────

    function renderAll() {
        drawFloor();
        renderSegments();
        renderButtons();
        renderSummary();
        paintLegend();
    }

    function showMessage(text, retry) {
        root.textContent = '';
        var m = el('div', 'dcp-msg', text);
        if (retry) {
            var b = el('button', 'dcp-panel-btn', 'Try again');
            b.type = 'button';
            b.addEventListener('click', function () { m.textContent = 'Loading the plan…'; loadPlan(); });
            m.appendChild(b);
        }
        root.appendChild(m);
    }

    function loadPlan() {
        if (dead) return Promise.resolve();
        closePanel();
        closeSheets();
        return fetch(URLS.plan + (PREVIEW ? '?preview=1' : ''), { credentials: 'same-origin' })
            .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
            .then(function (j) {
                if (dead) return;
                if (!j.published) {
                    // Removed since the page loaded: the old list comes back on reload.
                    location.reload();
                    return;
                }
                plan = j;
                devById = {};
                plan.devices.forEach(function (d) { d._rev = j.revision; devById[d.id] = d; });
                roomCache = {};
                // A new plan starts with nothing known: states (and pending
                // optimistic updates) belong to the plan they were read for.
                states = {};
                busy = {};
                busyOwner = {};
                presses = {};
                gesture = null;
                root.dataset.states = 'loading';
                delete root.dataset.statesRev;
                if (!ui.stage || !root.contains(ui.stage)) buildShell();
                if (!floorsOf(group).length) group = floorsOf('indoor').length ? 'indoor' : 'outside';
                pickDefaultFloor();
                renderAll();
                return fetchStates();
            })
            .catch(function (e) {
                if (dead) return;
                if (window.console) console.error('floor plan:', e && (e.stack || e.message || e));
                showMessage("Couldn't load the floor plan.", true);
            });
    }

    function fetchStates() {
        if (!plan || dead) return Promise.resolve();
        // Each request belongs to the plan it was made for. A response that
        // lands after another plan loaded (a slow read for the old revision)
        // is dropped: it neither fills the new plan's cache nor marks it
        // ready, nor counts as a failure.
        var asked = plan;
        var url = URLS.states + '?revision=' + asked.revision + (PREVIEW ? '&preview=1' : '');
        // Live state, never cached (and not queued behind an identical
        // request that is still out).
        return fetch(url, { credentials: 'same-origin', cache: 'no-store' }).then(function (r) {
            return r.json().catch(function () { return {}; }).then(function (j) { return { r: r, j: j }; });
        }).then(function (x) {
            if (dead || plan !== asked) return;
            if (x.r.status === 409) return loadPlan();
            if (x.r.ok && x.j.revision !== asked.revision) return;
            if (!x.r.ok) { haDown = true; root.dataset.states = 'down'; repaint(); return; }
            haDown = false;
            var now = Date.now();
            Object.keys(x.j.states || {}).forEach(function (id) {
                if ((busy[id] || 0) > now) return;
                states[id] = x.j.states[id];
            });
            // Tests (and anything else) can wait on this: the states for
            // this plan revision have arrived.
            root.dataset.states = 'ready';
            root.dataset.statesRev = String(plan.revision);
            repaint();
            refreshSheetStates();
        }).catch(function () {
            if (dead || plan !== asked) return;
            haDown = true;
            root.dataset.states = 'down';
            repaint();
        });
    }

    function visible() {
        var panel = root.closest('.dc-panel');
        return document.visibilityState === 'visible' && (!panel || panel.classList.contains('active'));
    }

    function poll() {
        clearTimeout(pollTimer);
        if (dead) return;
        pollTimer = setTimeout(function () {
            if (dead) return;
            (visible() ? fetchStates() : Promise.resolve()).then(poll, poll);
        }, POLL_MS);
    }

    function onVisibility() { if (!dead && visible()) fetchStates(); }
    function onKey(e) { if (e.key === 'Escape') closePanel(); }
    document.addEventListener('visibilitychange', onVisibility);
    document.addEventListener('keydown', onKey);
    document.addEventListener('pointerup', onPointerEnd, true);
    document.addEventListener('pointercancel', onPointerEnd, true);
    loadPlan().then(poll);

    // Stop everything this mount started (the editor's Back to editing).
    function destroy() {
        if (dead) return;
        dead = true;
        clearTimeout(pollTimer);
        document.removeEventListener('visibilitychange', onVisibility);
        document.removeEventListener('keydown', onKey);
        document.removeEventListener('pointerup', onPointerEnd, true);
        document.removeEventListener('pointercancel', onPointerEnd, true);
        if (resizeObs) resizeObs.disconnect();
        if (PHONE.removeEventListener && phoneHooked) PHONE.removeEventListener('change', onPhoneChange);
        closePanel();
        closeSheets();
        var t = document.getElementById('dcp-toast');
        if (t && root.contains(t)) t.remove();
        root.textContent = '';
    }
    return { destroy: destroy };
}

    window.BDHPlanView = { mount: mount, arrange: arrange };
    var guest = document.getElementById('dc-plan');
    if (guest) mount(guest);
})();
