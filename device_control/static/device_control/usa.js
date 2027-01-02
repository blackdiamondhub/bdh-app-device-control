/* TVs tab: "Internet via USA" (issue #82). Admins only; the page has no #usa-config otherwise.
 *
 * Each TV group has one card. What it shows comes from the hub (GET api/usa/); a change goes
 * through an admin action ticket from the hub (bdh.actionTicket) to POST api/usa/set/.
 *
 *   loading -> off | on | mixed | unknown | network | unmapped   (from a status read)
 *   toggle  -> pending ("Switching…", locked)
 *           -> settling (confirmed by the hub's read-back; locked until the next status read)
 *           -> unconfirmed ("Not confirmed" + Check; the write may or may not have landed,
 *              so it is never sent again: a later status read says what UniFi has)
 *           -> refused (back to what it was, with a toast saying why)
 *   settling/unconfirmed + a later status read -> that state, with "Restart streaming apps on
 *   this TV" when it's what was asked for.
 *
 * Statuses carry the hub's seq: one older than the last shown (or than a change's) is dropped,
 * so a slow read from before a change can't flip the toggle back. The route (invalid, stopped,
 * unreachable, not set up) and the tunnel are shown apart from each TV's own state. */
(function () {
    'use strict';
    var cfgEl = document.getElementById('usa-config');
    if (!cfgEl) return;
    var CFG = JSON.parse(cfgEl.textContent);
    var ROUTE = 'tvs_via_usa';
    var POLL_MS = 30000;
    var HINT_MS = 120000;

    var minSeq = -1;    // the newest seq shown or written; older statuses are dropped
    var fetchGen = 0;   // bumps per status read; a change waits for a read started after it
    var local = {};     // tv key -> {phase, want, gen, until}
    var last = null;    // the last status drawn

    var ROUTE_TEXT = {
        invalid: 'The USA route was changed in UniFi, so the USA switches are paused. Fix it in Settings, Network routes.',
        stopped: 'USA changes are stopped in Settings, Network routes.',
        unreachable: 'Can\u2019t reach UniFi right now, so these may be out of date.',
        not_configured: 'USA isn\u2019t set up yet. Pick each TV\u2019s UniFi client in Settings, Network routes.',
        error: 'Couldn\u2019t read the USA settings from the hub.',
    };
    var TUNNEL_DOWN = 'The USA tunnel is down. TVs set to USA may fall back to the local internet until it\u2019s back.';

    function cards() { return Array.prototype.slice.call(document.querySelectorAll('.dc-usa[data-usa-tv]')); }
    function keyOf(card) { return card.getAttribute('data-usa-tv').replace(/-/g, '_'); }
    function message(code) { return (code && CFG.messages[code]) || CFG.default_message; }
    function part(card, name) { return card.querySelector('[data-usa-' + name + ']'); }
    function tvOf(key) {
        if (!last || !last.tvs) return null;
        for (var i = 0; i < last.tvs.length; i++) if (last.tvs[i].key === key) return last.tvs[i];
        return null;
    }
    function newId() {
        var rnd = (window.crypto && crypto.getRandomValues) ? crypto.getRandomValues(new Uint32Array(2)).join('') : String(Math.random()).slice(2);
        return 'usa' + Date.now().toString(36) + rnd.slice(0, 12);
    }

    function toast(card, text) {
        var name = card.getAttribute('data-usa-name');
        var full = name ? name + ' TV: ' + text : text;
        if (window.bdh && typeof window.bdh.toast === 'function' && window.bdh.toast(full, 'warning') !== false) return;
        var t = document.getElementById('dc-toast');
        if (!t) {
            t = document.createElement('div');
            t.id = 'dc-toast';
            t.className = 'dc-toast';
            t.setAttribute('role', 'status');
            document.body.appendChild(t);
        }
        t.textContent = full;
        t.classList.add('show');
        clearTimeout(t._h);
        t._h = setTimeout(function () { t.classList.remove('show'); }, 6000);
    }

    function drawBanner() {
        var el = document.getElementById('usa-banner');
        if (!el) return;
        var text = '', bad = false;
        if (last && last.route_state && last.route_state !== 'ok') {
            text = ROUTE_TEXT[last.route_state] || ROUTE_TEXT.error;
            bad = last.route_state === 'invalid' || last.route_state === 'error';
        } else if (last && last.tunnel === 'down') {
            text = TUNNEL_DOWN;
        }
        el.textContent = text;
        el.hidden = !text;
        el.classList.toggle('is-error', bad);
        el.setAttribute('data-usa-route', last ? (last.route_state || '') : '');
        el.setAttribute('data-usa-tunnel', last ? (last.tunnel || '') : '');
    }

    /* One card from (status, local): sets the note, the toggle and data-usa-state. */
    function draw(card) {
        var key = keyOf(card);
        var tv = tvOf(key);
        var l = local[key];
        var input = part(card, 'input'), label = part(card, 'label'), note = part(card, 'note');
        var wrap = part(card, 'toggle'), check = part(card, 'check');
        var routeOk = !!last && last.route_state === 'ok';
        var state, text, checked = false, locked = true, showToggle = true, tone = '';

        if (l && l.hint && Date.now() > l.until) { delete local[key]; l = null; }

        if (l && (l.phase === 'pending' || l.phase === 'settling')) {
            state = 'pending';
            checked = l.want;
            text = l.phase === 'pending' ? (l.want ? 'Switching to USA\u2026' : 'Switching to local\u2026') : 'Checking\u2026';
        } else if (l && l.phase === 'unconfirmed') {
            state = 'unconfirmed';
            checked = l.want;
            tone = 'warn';
            text = 'Not confirmed. UniFi may not have it yet.';
        } else if (!last) {
            state = 'loading';
            text = 'Checking\u2026';
        } else if (!tv || last.route_state === 'error') {
            state = 'unknown';
            text = 'Unknown';
        } else if (tv.mode === 'network') {
            state = 'network';
            showToggle = false;
            text = tv.state === 'on' ? 'Via USA (network)'
                : tv.state === 'off' ? 'Local internet (the network\u2019s USA route is off)'
                : 'Via USA (network), can\u2019t check now';
            if (tv.state !== 'on') tone = 'warn';
        } else if (tv.mode === 'unmapped') {
            state = 'unmapped';
            text = 'Not set up. Pick its UniFi client in Settings, Network routes.';
        } else if (tv.state === 'on' || tv.state === 'off') {
            state = tv.state;
            checked = tv.state === 'on';
            locked = !routeOk;
            text = checked ? 'On. Its streaming apps see the USA.' : 'Off. Local internet.';
            if (checked && last.tunnel === 'down') { text = 'On, but the tunnel is down.'; tone = 'warn'; }
            if (l && l.hint) text = (checked ? 'On' : 'Off') + '. Restart streaming apps on this TV.';
        } else if (tv.state === 'mixed') {
            state = 'mixed';
            locked = !routeOk;
            tone = 'warn';
            text = 'Partly on. Switch it on or off to fix.';
        } else {
            state = 'unknown';
            text = 'Unknown';
        }

        card.setAttribute('data-usa-state', state);
        // Not .is-on: the TVs tab's badge counts .dc-card.is-on (TVs powered on).
        card.classList.toggle('usa-on', checked && state !== 'pending');
        card.classList.toggle('is-warn', tone === 'warn');
        note.textContent = text;
        wrap.hidden = !showToggle;
        input.checked = checked;
        input.disabled = locked;
        label.textContent = state === 'pending' ? '' : (checked ? 'USA' : 'Off');
        label.classList.toggle('is-on', checked);
        check.hidden = state !== 'unconfirmed';
    }

    function drawAll() { drawBanner(); cards().forEach(draw); }

    /* A status read (gen = the read's fetchGen). Returns false when it's older than what's shown. */
    function apply(data, gen) {
        if (typeof data.seq === 'number') {
            if (data.seq < minSeq) return false;
            minSeq = data.seq;
        }
        last = data;
        Object.keys(local).forEach(function (key) {
            var l = local[key];
            if ((l.phase !== 'settling' && l.phase !== 'unconfirmed') || !(gen > l.gen)) return;
            var tv = tvOf(key);
            var now = tv && tv.state;
            if (now === (l.want ? 'on' : 'off')) {
                local[key] = {phase: 'done', want: l.want, hint: true, until: Date.now() + HINT_MS};
            } else {
                delete local[key];
                var card = document.querySelector('.dc-usa[data-usa-tv="' + key.replace(/_/g, '-') + '"]');
                if (card && l.phase === 'unconfirmed') toast(card, 'UniFi doesn\u2019t show the change. Try again.');
            }
        });
        drawAll();
        return true;
    }

    var reading = null;
    function refresh() {
        if (!cards().length) return Promise.resolve();
        var gen = ++fetchGen;
        reading = fetch(CFG.status_url, {cache: 'no-store', credentials: 'same-origin'})
            .then(function (r) { return r.json(); })
            .then(function (d) {
                if (d && d.ok) apply(d, gen);
                else apply({route_state: 'error', tunnel: 'unknown', tvs: [], seq: null}, gen);
            })
            .catch(function () { apply({route_state: 'error', tunnel: 'unknown', tvs: [], seq: null}, gen); });
        return reading;
    }

    function ticketFor(key, want) {
        if (!window.bdh || typeof window.bdh.actionTicket !== 'function') {
            var e = new Error('no_shell');
            e.code = 'no_shell';
            return Promise.reject(e);
        }
        return window.bdh.actionTicket({op: 'network_routes.set', args: {route: ROUTE, tv: key, on: want}, request_id: newId()});
    }

    function change(card, want) {
        var key = keyOf(card);
        var tv = tvOf(key);
        if (!tv || tv.mode !== 'toggle' || !last || last.route_state !== 'ok' || (local[key] && !local[key].hint)) {
            draw(card);
            return Promise.resolve();
        }
        local[key] = {phase: 'pending', want: want};
        draw(card);
        return ticketFor(key, want)
            .then(function (t) {
                return fetch(CFG.set_url, {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: {'Content-Type': 'application/json', 'X-CSRFToken': CFG.csrf},
                    body: JSON.stringify({tv: key, on: want, request_id: t.request_id, bdh_ticket: t.ticket}),
                }).then(function (r) { return r.json(); });
            })
            .then(function (d) {
                if (!d || !d.ok) {
                    var e = new Error((d && d.error) || 'failed');
                    e.code = d && d.error;
                    throw e;
                }
                if (typeof d.seq === 'number' && d.seq > minSeq) minSeq = d.seq;
                if (d.result === 'unconfirmed') {
                    local[key] = {phase: 'unconfirmed', want: want, gen: fetchGen};
                    draw(card);
                    return;
                }
                local[key] = {phase: 'settling', want: want, gen: fetchGen};
                draw(card);
                return refresh();
            })
            .catch(function (err) {
                delete local[key];
                draw(card);
                toast(card, message(err && err.code));
            });
    }

    function tvsActive() {
        var panel = document.getElementById('panel-tvs');
        return !!panel && panel.classList.contains('active') && document.visibilityState !== 'hidden';
    }

    document.addEventListener('DOMContentLoaded', function () {
        cards().forEach(function (card) {
            part(card, 'input').addEventListener('change', function (e) { change(card, e.target.checked); });
            part(card, 'check').addEventListener('click', function () { refresh(); });
            draw(card);
        });
        drawBanner();
        refresh();
        setInterval(function () { if (tvsActive()) refresh(); }, POLL_MS);
        var tab = document.querySelector('.dc-tab[data-tab="tvs"]');
        if (tab) tab.addEventListener('click', function () { refresh(); });
        document.addEventListener('visibilitychange', function () { if (tvsActive()) refresh(); });
    });

    // For the tests (Selenium) and debugging.
    window.dcUsa = {
        apply: apply,
        refresh: refresh,
        change: change,
        state: function () { return {minSeq: minSeq, fetchGen: fetchGen, local: JSON.parse(JSON.stringify(local)), last: last}; },
    };
})();
