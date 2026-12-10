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

    function render() {
        var s = state.status;
        var title = document.getElementById('fp-status');
        var sub = document.getElementById('fp-substatus');
        title.textContent = s.published ? 'Published ' + when(s.published_at) : 'No plan yet: guests see the list';
        sub.textContent = s.unpublished_changes ? 'Draft has unpublished changes' : '';
        document.getElementById('fp-remove').disabled = !s.published;

        var box = document.getElementById('fp-history');
        box.textContent = '';
        if (!state.history.length) {
            var empty = document.createElement('div');
            empty.className = 'hst-row';
            var lb = document.createElement('div');
            lb.className = 'lbl';
            var sm0 = document.createElement('small');
            sm0.textContent = 'Nothing published yet.';
            lb.appendChild(sm0);
            empty.appendChild(lb);
            box.appendChild(empty);
            return;
        }
        state.history.forEach(function (h, i) {
            var row = document.createElement('div');
            row.className = 'hst-row';
            var lbl = document.createElement('div');
            lbl.className = 'lbl';
            var b = document.createElement('b');
            b.textContent = when(h.published_at) + (i === 0 && s.published ? ' · live' : '');
            var sm = document.createElement('small');
            sm.textContent = h.published_by ? 'Published by ' + h.published_by : 'Published';
            lbl.appendChild(b);
            lbl.appendChild(sm);
            row.appendChild(lbl);
            var ctl = document.createElement('div');
            ctl.className = 'ctl fp-wide';
            var btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'hst-btn ghost';
            btn.textContent = 'Restore';
            btn.setAttribute('data-revision', h.revision);
            btn.addEventListener('click', function () { restore(h.revision); });
            ctl.appendChild(btn);
            row.appendChild(ctl);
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

    document.getElementById('fp-remove').addEventListener('click', function () {
        ask('Remove the floor plan? Guests go back to the list. You can publish the draft again later.', 'Remove plan')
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
