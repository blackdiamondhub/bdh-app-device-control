/* TVs tab: "Internet via USA" (issue #82). Admins only; the page has no #usa-config otherwise.
 *
 * Each TV group has one card. What it shows comes from the hub (GET api/usa/); a change goes
 * through an admin action ticket from the hub (bdh.actionTicket) to POST api/usa/set/.
 *
 *   loading -> off | on | mixed | unknown | network | unmapped   (from a status read)
 *   toggle  -> pending ("Turning on…", locked)
 *           -> settling (confirmed by the hub's read-back; locked until the next status read)
 *           -> unconfirmed ("Not confirmed. Tap Check."; the write may or may not have landed,
 *              so it is never sent again: a later status read says what UniFi has). A lost,
 *              failed or unreadable reply to the set is unconfirmed too: it may have been sent.
 *           -> refused (the hub said no before writing: back to what it was, with a toast)
 *   settling/unconfirmed + a later status read that shows the TV on or off -> that state, with
 *   "Restart streaming apps." when it's what was asked for. A read that fails (or can't see the
 *   route) leaves an unconfirmed change unconfirmed.
 *
 * Every state is what UniFi has *configured* (read back), never where the traffic was seen to go.
 *
 * Statuses carry the hub's seq: one older than the last shown (or than a change's) is dropped, and
 * a read that finished after a newer one (fetchGen) is dropped too, failures included, so a slow
 * read from before a change can't flip the toggle back. The route (invalid, stopped, unreachable,
 * not set up) and the tunnel are shown in the banner, apart from each TV's own state. */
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
    var shownGen = 0;   // the newest read drawn; a read that started before it is dropped
    var local = {};     // tv key -> {phase, want, gen, until}
    var last = null;    // the last status drawn

    // {s} is "Settings → Network routes": a link when the hub can take us there, else bold text.
    var ROUTE_TEXT = {
        invalid: 'The TV route was changed in UniFi, so these switches are paused. Fix it in {s}.',
        stopped: 'Changes are stopped and the TV route is off. Allow them again in {s}.',
        stopping: 'Changes are stopped, but UniFi hasn\u2019t confirmed the TVs are off. Check in {s}.',
        unreachable: 'Can\u2019t reach UniFi right now, so these may be out of date.',
        not_configured: 'Not set up yet. Pick each TV in {s}.',
        error: 'Couldn\u2019t read the TV route from the hub.',
    };
    var TUNNEL_DOWN = 'The tunnel to Mercer Island is down. TVs that are on may fall back to the local internet until it\u2019s back.';
    var SETTINGS = 'Settings\u00a0\u2192 Network\u00a0routes';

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

    // Only inside a hub's shell (embed.js knows the hub's origin) does a data-bdh-nav link go anywhere.
    function canNavigate() { return !!window.bdh && window.bdh.embedded === true; }

    function routeKey() {
        if (!last || !last.route_state || last.route_state === 'ok') return '';
        if (last.route_state === 'stopped') return last.stop_state === 'disabled' ? 'stopped' : 'stopping';
        return ROUTE_TEXT[last.route_state] ? last.route_state : 'error';
    }

    function drawBanner() {
        var el = document.getElementById('usa-banner');
        if (!el) return;
        var span = el.querySelector('[data-usa-banner-text]');
        var key = routeKey();
        var down = !!last && last.tunnel === 'down';
        // The route text comes first; the tunnel warning is added, never dropped, when both apply.
        var text = key ? ROUTE_TEXT[key] + (down ? ' ' + TUNNEL_DOWN : '') : (down ? TUNNEL_DOWN : '');
        while (span.firstChild) span.removeChild(span.firstChild);
        var bits = text.split('{s}');
        bits.forEach(function (bit, i) {
            if (i) {
                var where;
                if (canNavigate()) {
                    where = document.createElement('a');
                    where.href = '#';
                    where.setAttribute('data-bdh-nav', 'netroutes_settings');
                    where.setAttribute('data-usa-settings', '');
                } else {
                    where = document.createElement('b');
                }
                where.textContent = SETTINGS;
                span.appendChild(where);
            }
            if (bit) span.appendChild(document.createTextNode(bit));
        });
        el.hidden = !text;
        el.setAttribute('data-usa-route', key || (last ? (last.route_state || '') : ''));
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
            text = l.phase === 'pending' ? (l.want ? 'Turning on\u2026' : 'Turning off\u2026') : 'Checking\u2026';
        } else if (l && l.phase === 'unconfirmed') {
            // Neutral: neither on nor off until a read shows which (UX #82).
            state = 'unconfirmed';
            text = 'Not confirmed. Tap Check.';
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
                : 'Unknown';
            if (tv.state === 'off') tone = 'warn';
            // The tunnel caveat stands on its own: whatever the TV route is doing (stopped, changed in
            // UniFi), a fixed TV whose network goes via USA says so when the tunnel is down.
            if (tv.state === 'on' && last.tunnel === 'down') {
                text = 'Via USA (network), but the tunnel is down.';
                tone = 'warn';
            }
        } else if (tv.mode === 'unmapped') {
            state = 'unmapped';
            text = 'Not set up. Pick it in ' + SETTINGS + '.';
        } else if (tv.state === 'on' || tv.state === 'off') {
            state = tv.state;
            checked = tv.state === 'on';
            locked = !routeOk;
            text = checked ? 'On.' : 'Off. Local internet.';
            if (checked && l && l.hint) text = 'On. Restart streaming apps.';
            if (checked && last.tunnel === 'down') { text = 'On, but the tunnel is down.'; tone = 'warn'; }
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
        label.textContent = (state === 'pending' || state === 'unconfirmed') ? '' : (checked ? 'On' : 'Off');
        label.classList.toggle('is-on', checked && state !== 'pending');
        check.hidden = state !== 'unconfirmed';
    }

    function drawAll() { drawBanner(); cards().forEach(draw); }

    /* A status read (gen = the read's fetchGen). Returns false when it's older than what's shown.
     * A failed read (no seq) still counts as shown, but never settles an unconfirmed change. */
    function apply(data, gen) {
        if (typeof gen === 'number') {
            if (gen < shownGen) return false;
            shownGen = gen;
        }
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
            } else if (l.phase === 'unconfirmed' && now !== 'on' && now !== 'off' && now !== 'mixed') {
                // The read couldn't see the TV (hub or UniFi down): still not confirmed.
            } else {
                delete local[key];
                var card = document.querySelector('.dc-usa[data-usa-tv="' + key.replace(/_/g, '-') + '"]');
                if (card && l.phase === 'unconfirmed') toast(card, 'UniFi doesn\u2019t show the change. Try again.');
            }
        });
        drawAll();
        return true;
    }

    /* Each status read is bounded: a read that hasn't answered in READ_MS counts as failed (the
     * banner says so) instead of leaving the page with no state until the next poll. The first
     * read that fails is tried again once, soon. ready resolves with the first result, good or
     * failed (Selenium waits on it). */
    var READ_MS = 8000;
    var FIRST_RETRY_MS = 2000;
    var firstRetried = false;
    var readyDone = false, readyResolve;
    var ready = new Promise(function (resolve) { readyResolve = resolve; });
    function settle(data, gen) {
        apply(data, gen);
        if (!readyDone) {
            readyDone = true;
            readyResolve(last);
        }
        if (data.seq === null && !firstRetried) {
            firstRetried = true;
            setTimeout(refresh, FIRST_RETRY_MS);
        } else if (data.seq !== null) {
            firstRetried = true;  // a good read: later failures wait for the poll or Check
        }
    }

    var reading = null;
    function refresh() {
        if (!cards().length) return Promise.resolve();
        var gen = ++fetchGen;
        var failed = {route_state: 'error', tunnel: 'unknown', tvs: [], seq: null};
        var ctl = typeof AbortController === 'function' ? new AbortController() : null;
        var timer;
        var timeout = new Promise(function (resolve, reject) {
            timer = setTimeout(function () {
                if (ctl) ctl.abort();
                reject(new Error('timeout'));
            }, READ_MS);
        });
        var read = fetch(CFG.status_url, {cache: 'no-store', credentials: 'same-origin', signal: ctl ? ctl.signal : undefined})
            .then(function (r) { return r.json(); });
        reading = Promise.race([read, timeout])
            .then(function (d) { settle(d && d.ok ? d : failed, gen); },
                  function () { settle(failed, gen); })
            .then(function () { clearTimeout(timer); });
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

    /* The set's reply: {ok: true, ...}, a refusal {code} (nothing was written), or null when it may
     * have been sent (no reply, not JSON, or not an answer this app wrote). */
    function readReply(r) {
        return r.json().then(function (d) {
            if (d && d.ok === true) return d;
            if (d && d.ok === false && typeof d.error === 'string') return {refused: d.error};
            return null;
        }, function () { return null; });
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
        function unconfirmed() {
            local[key] = {phase: 'unconfirmed', want: want, gen: fetchGen};
            draw(card);
        }
        function refused(code) {
            delete local[key];
            draw(card);
            toast(card, message(code));
        }
        return ticketFor(key, want).then(function (t) {
            // From here on the change may reach the hub: anything but a readable answer is unconfirmed.
            return fetch(CFG.set_url, {
                method: 'POST',
                credentials: 'same-origin',
                headers: {'Content-Type': 'application/json', 'X-CSRFToken': CFG.csrf},
                body: JSON.stringify({tv: key, on: want, request_id: t.request_id, bdh_ticket: t.ticket}),
            }).then(readReply, function () { return null; }).then(function (d) {
                if (d === null) return unconfirmed();
                if (d.refused) return refused(d.refused);
                if (typeof d.seq === 'number' && d.seq > minSeq) minSeq = d.seq;
                if (d.result === 'confirmed' || d.result === 'unchanged') {
                    local[key] = {phase: 'settling', want: want, gen: fetchGen};
                    draw(card);
                    return refresh();
                }
                return unconfirmed();
            });
        }, function (err) {
            refused(err && err.code);  // no ticket: nothing was sent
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
        ready: ready,
        state: function () { return {minSeq: minSeq, fetchGen: fetchGen, local: JSON.parse(JSON.stringify(local)), last: last, ready: readyDone}; },
    };
})();
