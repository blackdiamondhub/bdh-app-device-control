/* Floor plan guest view for the Controls Lights tab.
 *
 * Draws the published plan (walls, doors, windows, furniture, room names)
 * as SVG and puts a button on every placed device. Tap an off light to turn
 * it on (and open the brightness panel when it dims); tap an on light for
 * the panel; tap a shade for Up / Stop / Down; tap a fan, heater or switch
 * to switch it. Guests only ever get device ids from the server: no entity
 * ids, no photos, nothing hidden. This file never loads the editor.
 */
(function () {
    'use strict';

    var root = document.getElementById('dc-plan');
    if (!root) return;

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
    var pollTimer = null;
    var openPanel = null;     // {device, el}
    var view = null;          // {minX, minY, w, h} in plan units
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
    function toast(msg) {
        if (window.bdh && typeof window.bdh.toast === 'function') window.bdh.toast(msg);
        else {
            var t = document.getElementById('dcp-toast') || root.appendChild(el('div', 'dcp-toast'));
            t.id = 'dcp-toast';
            t.textContent = msg;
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
    function post(url, body) {
        if (PREVIEW) body.preview = true;
        return fetch(url, {
            method: 'POST', credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf() },
            body: JSON.stringify(body)
        }).then(function (r) {
            return r.json().catch(function () { return {}; }).then(function (j) {
                j._status = r.status;
                return j;
            });
        });
    }
    function lc(s) { return (s || '').toLowerCase(); }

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
        return !!s && (s.state === 'missing' || s.state === 'unavailable');
    }
    function lightsOnFloor(fid, inFloorOffOnly) {
        return plan.devices.filter(function (d) {
            return d.kind === 'light' && d.floor === fid && isOn(d.id) &&
                (inFloorOffOnly == null || d.in_floor_off === inFloorOffOnly);
        });
    }

    // ── shell ──────────────────────────────────────────────────────────

    var ui = {};
    function buildShell() {
        root.textContent = '';
        root.classList.add('dcp-ready');
        ui.stage = el('div', 'dcp-stage');
        ui.svg = svg('svg', { 'class': 'dcp-svg', role: 'img', 'aria-label': 'Floor plan' });
        ui.stage.appendChild(ui.svg);
        ui.layer = el('div', 'dcp-layer');
        ui.stage.appendChild(ui.layer);
        ui.status = el('div', 'dcp-stage-msg');
        ui.status.hidden = true;
        ui.stage.appendChild(ui.status);

        ui.side = el('div', 'dcp-side');
        ui.seg = el('div', 'dcp-card dcp-seg');
        ui.floorTabs = el('div', 'dcp-card dcp-seg dcp-floors');
        ui.summary = el('div', 'dcp-card dcp-summary');
        ui.more = el('button', 'dcp-card dcp-more');
        ui.more.type = 'button';
        ui.more.addEventListener('click', openMore);
        ui.legend = buildLegend();

        // Phone order: segments, floors, plan, summary, more, legend (CSS grid areas).
        ui.side.appendChild(ui.seg);
        ui.side.appendChild(ui.floorTabs);
        ui.side.appendChild(ui.summary);
        ui.side.appendChild(ui.more);
        ui.side.appendChild(ui.legend);
        root.appendChild(ui.stage);
        root.appendChild(ui.side);

        ui.stage.addEventListener('click', function (e) {
            if (e.target === ui.stage || e.target === ui.svg || e.target.closest('svg.dcp-svg')) closePanel();
        });
        if (window.ResizeObserver) new ResizeObserver(layoutButtons).observe(ui.stage);
        else window.addEventListener('resize', layoutButtons);
    }

    function buildLegend() {
        var c = el('div', 'dcp-card dcp-legend');
        function row(btnCls, iconName, text) {
            var r = el('div', 'dcp-legend-row');
            var b = el('span', 'dcp-btn dcp-legend-btn ' + btnCls);
            b.innerHTML = ICON.svg(iconName);
            r.appendChild(b);
            r.appendChild(el('span', '', text));
            c.appendChild(r);
        }
        row('round on', 'ceiling', 'On');
        row('round', 'ceiling', 'Off');
        row('round on dim', 'ceiling', "Tap a light that's off to turn it on. Tap a light that's on to dim it or turn it off. The ring shows how bright.");
        row('square on', 'fan', 'Square buttons are fans, heaters and shades. Tap a fan or heater to switch it. Tap a shade on its window for Up, Stop and Down.');
        return c;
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
            var b = el('button', 'dcp-seg-btn' + (f.id === floorId ? ' active' : ''), f.name);
            b.type = 'button';
            b.addEventListener('click', function () {
                if (floorId === f.id) return;
                floorId = f.id;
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
        var rooms = plan.rooms.filter(function (r) { return r.floor === floorId; });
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
        if (!xs.length) { xs = [0, 100]; ys = [0, 100]; }
        var minX = Math.min.apply(null, xs), maxX = Math.max.apply(null, xs);
        var minY = Math.min.apply(null, ys), maxY = Math.max.apply(null, ys);
        var pad = Math.max(maxX - minX, maxY - minY) * 0.03 + 12;
        view = { minX: minX - pad, minY: minY - pad, w: maxX - minX + 2 * pad, h: maxY - minY + 2 * pad };
        s.setAttribute('viewBox', [view.minX, view.minY, view.w, view.h].join(' '));
        s.setAttribute('preserveAspectRatio', 'xMidYMid meet');
        ui.stage.style.setProperty('--dcp-aspect', String(view.w / view.h));

        var defs = svg('defs', {}, s);
        var hatch = svg('pattern', { id: 'dcp-hatch', width: 12, height: 12, patternUnits: 'userSpaceOnUse',
            patternTransform: 'rotate(45)' }, defs);
        svg('line', { x1: 0, y1: 0, x2: 0, y2: 12, 'class': 'dcp-hatch-line' }, hatch);

        var gRooms = svg('g', { 'class': 'dcp-rooms' }, s);
        var gFurn = svg('g', { 'class': 'dcp-furn' }, s);
        var gWalls = svg('g', { 'class': 'dcp-walls' }, s);
        var gOpen = svg('g', { 'class': 'dcp-openings' }, s);
        var gLabels = svg('g', { 'class': 'dcp-labels' }, s);

        rooms.forEach(function (r) {
            var pts = r.loop.map(function (st) {
                var e = E[st.edge];
                return V[st.reversed ? e.v2 : e.v1];
            });
            if (pts.some(function (p) { return !p; })) return;
            var d = 'M' + pts.map(function (p) { return p.x + ' ' + p.y; }).join('L') + 'Z';
            svg('path', { d: d, 'class': 'dcp-room' + (r.outdoor ? ' outdoor' : '') }, gRooms);
            if (r.name) {
                var c = labelPoint(pts);
                var t = svg('text', { x: c.x, y: c.y, 'class': 'dcp-room-name' }, gLabels);
                t.textContent = r.name.toUpperCase();
            }
        });

        furn.forEach(function (f) { drawFurniture(gFurn, f); });

        edges.forEach(function (e) {
            var a = V[e.v1], b = V[e.v2];
            svg('line', { x1: a.x, y1: a.y, x2: b.x, y2: b.y, 'class': 'dcp-wall ' + e.kind }, gWalls);
        });

        openings.forEach(function (o) { drawOpening(gOpen, o, V[E[o.edge].v1], V[E[o.edge].v2]); });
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
        // Shades bound to a window or door sit in its middle.
        var V = verticesById(), E = {}, out = [];
        plan.edges.forEach(function (e) { E[e.id] = e; });
        plan.openings.forEach(function (o) {
            var e = E[o.edge];
            if (!o.device || !e || e.floor !== floorId) return;
            var a = V[e.v1], b = V[e.v2], len = Math.hypot(b.x - a.x, b.y - a.y) || 1;
            out.push({ device: o.device, x: a.x + ((b.x - a.x) * o.offset) / len, y: a.y + ((b.y - a.y) * o.offset) / len });
        });
        return out;
    }

    function renderButtons() {
        ui.layer.textContent = '';
        if (!floorId) return;
        var spots = plan.pins.filter(function (p) { return p.floor === floorId; })
            .map(function (p) { return { device: p.device, x: p.x, y: p.y }; })
            .concat(shadeSpots());
        spots.forEach(function (sp) {
            var d = devById[sp.device];
            if (!d) return;   // not linked or hidden: the server already left it out
            var b = makeButton(d);
            b._pos = sp;
            ui.layer.appendChild(b);
        });
        layoutButtons();
    }

    function makeButton(d, extraCls) {
        var b = el('button', 'dcp-btn ' + (ROUND[d.kind] ? 'round' : 'square') + (extraCls ? ' ' + extraCls : ''));
        b.type = 'button';
        b.dataset.device = d.id;
        b.innerHTML = ICON.svg(d.icon || defaultIcon(d));
        b.addEventListener('click', function (e) {
            e.stopPropagation();
            tap(d, b);
        });
        paintButton(b, d);
        return b;
    }

    function defaultIcon(d) {
        return { light: 'ceiling', shade: 'shade', fan: 'fan', heater: 'heater' }[d.kind] || 'switch';
    }

    function paintButton(b, d) {
        var s = states[d.id] || {};
        var on = isOn(d.id), dead = isDead(d.id);
        // Shades stay neutral: open/closed isn't "on" (the title says which).
        b.classList.toggle('on', on && !dead && d.kind !== 'shade');
        b.classList.toggle('dead', dead);
        b.classList.toggle('dim', d.kind === 'light' && on && s.dimmable && s.brightness != null);
        b.style.setProperty('--b', on && s.brightness != null ? s.brightness : 100);
        var what = d.label + ': ' + stateText(d);
        b.setAttribute('aria-label', what);
        b.title = what;
    }

    function stateText(d) {
        var s = states[d.id];
        if (!s) return haDown ? 'Not responding right now' : '';
        if (s.state === 'missing' || s.state === 'unavailable') return 'Not responding right now';
        if (d.kind === 'shade') {
            if (s.position != null) return s.position >= 95 ? 'Up' : s.position <= 5 ? 'Down' : s.position + '% open';
            return { open: 'Up', closed: 'Down', opening: 'Going up', closing: 'Going down' }[s.state] || s.state;
        }
        if (s.state === 'on') return d.kind === 'light' && s.brightness != null ? 'On · ' + s.brightness + '%' : 'On';
        return s.state === 'off' ? 'Off' : s.state;
    }

    function layoutButtons() {
        if (!view) return;
        var r = ui.layer.getBoundingClientRect();
        var sc = Math.min(r.width / view.w, r.height / view.h);
        var ox = (r.width - view.w * sc) / 2, oy = (r.height - view.h * sc) / 2;
        ui.layer.querySelectorAll('.dcp-btn').forEach(function (b) {
            var p = b._pos;
            b.style.left = (ox + (p.x - view.minX) * sc) + 'px';
            b.style.top = (oy + (p.y - view.minY) * sc) + 'px';
        });
        if (openPanel) placePanel();
    }

    function repaint() {
        document.querySelectorAll('#dc-plan .dcp-btn[data-device]').forEach(function (b) {
            var d = devById[b.dataset.device];
            if (d) paintButton(b, d);
        });
        renderSegments();
        renderSummary();
        if (openPanel) fillPanel();
    }

    // ── tap, panel and actions ─────────────────────────────────────────

    function tap(d, b) {
        if (isDead(d.id) || (haDown && !states[d.id])) {
            toast(d.label + ': not responding right now');
            return;
        }
        var s = states[d.id] || {};
        if (d.kind === 'shade') return showPanel(d, b);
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
        p.textContent = '';
        p.appendChild(el('div', 'dcp-panel-name', d.label));
        if (d.kind === 'shade') {
            p.appendChild(el('div', 'dcp-panel-value', stateText(d)));
            [['Up', 'open'], ['Stop', 'stop'], ['Down', 'close']].forEach(function (x) {
                var b = el('button', 'dcp-panel-btn', x[0]);
                b.type = 'button';
                b.addEventListener('click', function () { act(d, x[1], null); });
                p.appendChild(b);
            });
            return;
        }
        var on = isOn(d.id), pct = on ? (s.brightness != null ? s.brightness : 100) : 0;
        p.appendChild(el('div', 'dcp-panel-value', on ? pct + '%' : 'Off'));
        var track = el('div', 'dcp-slider');
        track.setAttribute('role', 'slider');
        track.setAttribute('aria-label', 'Brightness');
        track.setAttribute('aria-valuemin', '1');
        track.setAttribute('aria-valuemax', '100');
        track.setAttribute('aria-valuenow', String(pct));
        track.tabIndex = 0;
        var fill = el('div', 'dcp-slider-fill');
        fill.style.height = pct + '%';
        track.appendChild(fill);
        p.appendChild(track);
        wireSlider(track, fill, d);
        var off = el('button', 'dcp-panel-btn', on ? 'Turn off' : 'Turn on');
        off.type = 'button';
        off.addEventListener('click', function () {
            act(d, on ? 'off' : 'on', null);
            if (on) closePanel();
        });
        p.appendChild(off);
    }

    function wireSlider(track, fill, d) {
        var dragging = false, last = null;
        function valueAt(ev) {
            var r = track.getBoundingClientRect();
            var v = Math.round(((r.bottom - ev.clientY) / r.height) * 100);
            return Math.max(1, Math.min(100, v));
        }
        function show(v) {
            fill.style.height = v + '%';
            track.setAttribute('aria-valuenow', String(v));
            var val = openPanel && openPanel.el.querySelector('.dcp-panel-value');
            if (val) val.textContent = v + '%';
        }
        track.addEventListener('pointerdown', function (ev) {
            dragging = true;
            track.setPointerCapture(ev.pointerId);
            busy[d.id] = Date.now() + 60000;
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
            if (last != null) act(d, 'on', last);
        }
        track.addEventListener('pointerup', end);
        track.addEventListener('pointercancel', end);
        track.addEventListener('keydown', function (ev) {
            var cur = parseInt(track.getAttribute('aria-valuenow'), 10) || 0;
            var step = { ArrowUp: 10, ArrowRight: 10, ArrowDown: -10, ArrowLeft: -10 }[ev.key];
            if (!step) return;
            ev.preventDefault();
            var v = Math.max(1, Math.min(100, cur + step));
            show(v);
            act(d, 'on', v);
        });
    }

    function placePanel() {
        var p = openPanel.el, b = openPanel.anchor;
        var host = p.parentNode.getBoundingClientRect(), br = b.getBoundingClientRect();
        var pw = p.offsetWidth, ph = p.offsetHeight;
        var x = br.right - host.left + 12;
        if (x + pw > host.width - 8) x = br.left - host.left - pw - 12;
        x = Math.max(8, x);
        var y = br.top - host.top + br.height / 2 - ph / 2;
        y = Math.max(8, Math.min(host.height - ph - 8, y));
        p.style.left = x + 'px';
        p.style.top = y + 'px';
    }

    function closePanel() {
        if (!openPanel) return;
        openPanel.anchor.classList.remove('selected');
        openPanel.el.remove();
        openPanel = null;
    }

    function act(d, action, value) {
        var prev = states[d.id] ? JSON.parse(JSON.stringify(states[d.id])) : null;
        var s = states[d.id] = states[d.id] || {};
        if (action === 'on') { s.state = 'on'; if (value != null) s.brightness = value; }
        else if (action === 'off') s.state = 'off';
        busy[d.id] = Date.now() + 4000;
        repaint();
        return post(URLS.action, { device_id: d.id, plan_revision: plan.revision, action: action, value: value })
            .then(function (j) {
                if (j._status === 409 && j.stale) {
                    toast('Plan updated, try again');
                    return loadPlan();
                }
                if (!j.ok) {
                    if (prev) states[d.id] = prev; else delete states[d.id];
                    busy[d.id] = 0;
                    repaint();
                    toast(d.label + ': ' + (j.error || 'not responding right now').replace(/^./, function (c) { return c.toLowerCase(); }));
                    return;
                }
                setTimeout(function () { busy[d.id] = 0; fetchStates(); }, 2500);
            })
            .catch(function () {
                if (prev) states[d.id] = prev;
                busy[d.id] = 0;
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
        var head = el('div', 'dcp-sum-head');
        var dot = el('span', 'dcp-sum-dot' + (on.length ? ' on' : ''));
        head.appendChild(dot);
        head.appendChild(el('span', '', on.length ? on.length + (on.length === 1 ? ' light on, ' : ' lights on, ') + lc(name)
            : 'All lights off, ' + lc(name)));
        c.appendChild(head);
        var others = floorsOf(group).filter(function (f) { return f.id !== floorId; });
        if (others.length) {
            c.appendChild(el('div', 'dcp-sum-sub', 'Other floors: ' + others.map(function (f) {
                return lc(f.name).replace(/ floor$/, '') + ' ' + lightsOnFloor(f.id).length;
            }).join(' · ')));
        }
        var targets = plan.devices.filter(function (d) { return d.kind === 'light' && d.floor === floorId && d.in_floor_off; });
        if (targets.length) {
            var btn = el('button', 'dcp-floor-off', 'Turn off ' + lc(name) + ' lights');
            btn.type = 'button';
            btn.disabled = !lightsOnFloor(floorId, true).length;
            btn.addEventListener('click', function () { floorOff(btn); });
            c.appendChild(btn);
        }
        var left = plan.devices.filter(function (d) { return d.kind === 'light' && d.floor === floorId && !d.in_floor_off; });
        if (left.length) {
            var lOn = left.filter(function (d) { return isOn(d.id); }).length;
            var names = left.slice(0, 3).map(function (d) { return d.label; });
            var txt = names.join(', ') + (left.length > 3 ? ' and ' + (left.length - 3) + ' more' : '') + ' not included' +
                (lOn ? ' (' + lOn + ' on)' : '');
            c.appendChild(el('div', 'dcp-sum-sub', txt));
        }
        if (haDown) c.appendChild(el('div', 'dcp-sum-warn', "Home Assistant isn't answering. Showing the last known state."));
        renderMoreRow();
    }

    function floorOff(btn) {
        btn.disabled = true;
        btn.textContent = 'Turning off…';
        post(URLS.floorOff, { floor_id: floorId, plan_revision: plan.revision }).then(function (j) {
            if (j._status === 409 && j.stale) { toast('Plan updated, try again'); return loadPlan(); }
            if (j.failed && j.failed.length) toast("Couldn't turn off: " + j.failed.join(', '));
            else if (j.skipped && j.skipped.length) toast('Not responding right now: ' + j.skipped.join(', '));
            fetchStates();
        }).catch(function () {
            toast('Not responding right now');
        }).then(renderSummary);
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
        sh.appendChild(el('p', 'dcp-sheet-sub', "Lights the owner added here because they aren't drawn on a floor."));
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
        function done() { closePanel(); back.remove(); document.removeEventListener('keydown', esc); }
        function esc(e) { if (e.key === 'Escape') done(); }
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
        closePanel();
        return fetch(URLS.plan + (PREVIEW ? '?preview=1' : ''), { credentials: 'same-origin' })
            .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
            .then(function (j) {
                if (!j.published) {
                    // Removed since the page loaded: the old list comes back on reload.
                    location.reload();
                    return;
                }
                plan = j;
                devById = {};
                plan.devices.forEach(function (d) { devById[d.id] = d; });
                states = {};
                if (!ui.stage || !root.contains(ui.stage)) buildShell();
                if (!floorsOf(group).length) group = floorsOf('indoor').length ? 'indoor' : 'outside';
                pickDefaultFloor();
                renderAll();
                return fetchStates();
            })
            .catch(function () { showMessage("Couldn't load the floor plan.", true); });
    }

    function fetchStates() {
        if (!plan) return Promise.resolve();
        var url = URLS.states + '?revision=' + plan.revision + (PREVIEW ? '&preview=1' : '');
        return fetch(url, { credentials: 'same-origin' }).then(function (r) {
            return r.json().catch(function () { return {}; }).then(function (j) { return { r: r, j: j }; });
        }).then(function (x) {
            if (x.r.status === 409) return loadPlan();
            if (!x.r.ok) { haDown = true; repaint(); return; }
            haDown = false;
            var now = Date.now();
            Object.keys(x.j.states || {}).forEach(function (id) {
                if ((busy[id] || 0) > now) return;
                states[id] = x.j.states[id];
            });
            repaint();
            refreshSheetStates();
        }).catch(function () { haDown = true; repaint(); });
    }

    function visible() {
        var panel = root.closest('.dc-panel');
        return document.visibilityState === 'visible' && (!panel || panel.classList.contains('active'));
    }

    function poll() {
        clearTimeout(pollTimer);
        pollTimer = setTimeout(function () {
            (visible() ? fetchStates() : Promise.resolve()).then(poll, poll);
        }, POLL_MS);
    }

    document.addEventListener('visibilitychange', function () { if (visible()) fetchStates(); });
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape') closePanel(); });
    loadPlan().then(poll);
})();
