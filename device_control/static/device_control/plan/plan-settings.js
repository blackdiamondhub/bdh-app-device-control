/* Floor plan Settings card: status, history (Restore), Download/Import and Remove. */
(function () {
    'use strict';
    var root = document.getElementById('fp-settings');
    if (!root) return;
    var csrf = root.querySelector('[name=csrfmiddlewaretoken]').value;
    var tz = root.getAttribute('data-tz') || undefined;
    var msg = document.getElementById('fp-msg');
    var state = {
        status: JSON.parse(document.getElementById('fp-initial-status').textContent),
        history: JSON.parse(document.getElementById('fp-initial-history').textContent)
    };

    function when(iso) {
        if (!iso) return '';
        var d = new Date(iso);
        try {
            // "Today 4:12 PM", "Yesterday 9:30 PM", "Saturday 2:05 PM", then a date.
            var o = { timeZone: tz };
            var day = function (x) { return x.toLocaleDateString('en-CA', o); };
            var time = d.toLocaleTimeString(undefined, { timeZone: tz, hour: 'numeric', minute: '2-digit' });
            var now = new Date();
            var age = (now - d) / 86400000;
            if (day(d) === day(now)) return 'Today ' + time;
            if (day(d) === day(new Date(now - 86400000))) return 'Yesterday ' + time;
            if (age > 0 && age < 6) return d.toLocaleDateString(undefined, { timeZone: tz, weekday: 'long' }) + ' ' + time;
            return d.toLocaleString(undefined, {
                timeZone: tz, month: 'short', day: 'numeric', year: 'numeric',
                hour: 'numeric', minute: '2-digit'
            });
        } catch (e) {
            return d.toLocaleString();
        }
    }

    function show(text) {
        msg.textContent = text || '';
        msg.hidden = !text;
    }

    function ask(message, ok) {
        if (window.bdh && bdh.confirm) return bdh.confirm(message, {ok: ok});
        return Promise.resolve(false);
    }

    function api(url, body, opts) {
        opts = opts || {};
        return fetch(url, {
            method: opts.method || 'POST',
            credentials: 'same-origin',
            headers: Object.assign({'X-CSRFToken': csrf},
                opts.raw ? {'Content-Type': opts.type || 'application/octet-stream'} : {'Content-Type': 'application/json'}),
            body: opts.method === 'GET' ? undefined : (opts.raw ? body : JSON.stringify(body || {}))
        }).then(function (r) {
            return r.json().catch(function () { return {}; }).then(function (data) {
                if (!r.ok) {
                    var e = new Error(data.error || ('Request failed (' + r.status + ')'));
                    e.status = r.status;
                    throw e;
                }
                return data;
            });
        });
    }

    function ago(iso) {
        if (!iso) return '';
        var s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
        if (s < 60) return 'just now';
        if (s < 3600) { var m = Math.round(s / 60); return m + (m === 1 ? ' minute ago' : ' minutes ago'); }
        return when(iso);
    }

    function el(tag, cls, text) {
        var e = document.createElement(tag);
        if (cls) e.className = cls;
        if (text != null) e.textContent = text;
        return e;
    }

    function render() {
        var s = state.status;
        var phone = window.matchMedia && window.matchMedia('(max-width: 600px)').matches;
        var dot = document.querySelector('#fp-st-pub .fp-dot');
        dot.className = 'fp-dot' + (s.published ? '' : ' none');
        document.getElementById('fp-status').textContent = s.published ? 'Published' : 'Not published';
        var meta = s.published
            ? [when(s.published_at), s.published_by, s.published_summary].filter(Boolean).join(' · ')
            : 'Guests see the list of lights';
        document.getElementById('fp-status-meta').textContent = meta;
        var dirty = !!s.unpublished_changes;
        document.getElementById('fp-st-draft').hidden = !dirty;
        document.getElementById('fp-draft-meta').textContent = dirty ? 'Saved ' + ago(s.draft_saved_at) + ' · not published' : '';
        document.getElementById('fp-discard').hidden = !(dirty && s.published);
        document.getElementById('fp-remove').disabled = !s.published;

        var box = document.getElementById('fp-history');
        box.textContent = '';
        document.getElementById('fp-history-note').hidden = !state.history.length;
        if (!state.history.length) {
            box.appendChild(el('p', 'fp-note', 'Nothing published yet.'));
            return;
        }
        var oldest = state.history[state.history.length - 1].revision;
        state.history.forEach(function (h) {
            var row = el('div', 'fp-h');
            var tx = el('span', 'tx', when(h.published_at));
            var first = h.revision === oldest && state.history.length < 20;
            tx.appendChild(el('small', null, [h.published_by, first ? 'first plan' : 'published'].filter(Boolean).join(' · ')));
            row.appendChild(tx);
            if (s.published && h.revision === s.published_revision) {
                row.appendChild(el('span', 'fp-tag', 'Guests see this'));
            } else if (!phone) {
                var btn = el('button', 'fp-btn');
                btn.type = 'button';
                btn.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 12a8 8 0 1 0 2.3-5.7L4 8.6"/><path d="M4 4v4.6h4.6"/><path d="M12 8v4.5l3 2"/></svg>';
                btn.appendChild(document.createTextNode('Restore'));
                btn.setAttribute('data-revision', h.revision);
                btn.addEventListener('click', function () { restore(h.revision); });
                row.appendChild(btn);
            }
            box.appendChild(row);
        });
    }
    function refresh() {
        return api(root.getAttribute('data-status-url'), null, {method: 'GET'}).then(function (d) {
            state.status = d.status;
            state.history = d.history;
            render();
        });
    }

    function restore(revision) {
        ask('Load this version into the draft? Unpublished edits will be discarded.', 'Load into draft')
            .then(function (ok) {
                if (!ok) return;
                show('');
                return api(root.getAttribute('data-restore-url'), {
                    revision: revision, base_revision: state.status.draft_revision
                }).then(function () {
                    window.location.href = root.getAttribute('data-editor-url');
                });
            })
            .catch(function (e) { show(e.message); refresh(); });
    }

    document.getElementById('fp-discard').addEventListener('click', function () {
        ask('Discard the draft? It goes back to the plan guests see now.', 'Discard draft')
            .then(function (ok) {
                if (!ok) return;
                show('');
                return api(root.getAttribute('data-discard-url'), {base_revision: state.status.draft_revision}).then(refresh);
            })
            .catch(function (e) { show(e.message); refresh(); });
    });

    document.getElementById('fp-remove').addEventListener('click', function () {
        ask('Remove the floor plan? Guests go back to the list of lights. The draft and history are kept, so you can publish again later.', 'Remove floor plan')
            .then(function (ok) {
                if (!ok) return;
                show('');
                return api(root.getAttribute('data-remove-url'), {}).then(refresh);
            })
            .catch(function (e) { show(e.message); });
    });

    var file = document.getElementById('fp-import-file');
    document.getElementById('fp-import').addEventListener('click', function () { file.click(); });
    file.addEventListener('change', function () {
        var f = file.files && file.files[0];
        file.value = '';
        if (!f) return;
        ask('Replace the draft with "' + f.name + '"? Unpublished edits will be discarded.', 'Import')
            .then(function (ok) {
                if (!ok) return;
                show('');
                var url = root.getAttribute('data-import-url') + '?base_revision=' +
                    encodeURIComponent(state.status.draft_revision == null ? '' : state.status.draft_revision);
                return api(url, f, {raw: true, type: 'application/zip'}).then(function () {
                    if (window.bdh && bdh.toast) bdh.toast('Plan imported into the draft');
                    return refresh();
                });
            })
            .catch(function (e) { show(e.message); refresh(); });
    });

    render();
})();
