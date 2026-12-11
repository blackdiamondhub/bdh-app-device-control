/* BlackDiamondHub replacement for Floorplan Studio's api.js (see ../FORK.md).
 *
 * The editor talks to the BDH app's Django endpoints instead of the FPS Node
 * server. Only the calls the BDH build uses are kept; the rest reject, so a
 * leftover caller fails loudly in testing rather than fetching a path that
 * doesn't exist. Every URL comes from the page (data-* on #fpe-root), so
 * nothing here knows the app's prefix.
 */
window.API = (function () {
  'use strict';

  const root = document.getElementById('fpe-root');
  const url = (name) => root.dataset[name];
  const csrf = () => {
    const el = document.querySelector('input[name=csrfmiddlewaretoken]');
    return el ? el.value : '';
  };

  async function req(path, opts) {
    const o = Object.assign({ credentials: 'same-origin' }, opts);
    o.headers = Object.assign({ 'Content-Type': 'application/json', 'X-CSRFToken': csrf() }, (opts && opts.headers) || {});
    const res = await fetch(path, o);
    const text = await res.text();
    let body = null;
    if (text) { try { body = JSON.parse(text); } catch (e) { body = null; } }
    if (!res.ok) {
      const err = new Error((body && body.error) || `The hub answered ${res.status}`);
      err.status = res.status;
      err.body = body;
      throw err;
    }
    return body;
  }

  /* The last document the server accepted, and its revision: the base of
   * the next save, and where fromFps finds what FPS has no place for. */
  const state = { doc: null, revision: null, status: null, haOk: null };

  async function json(path) {
    const res = await fetch(path, { credentials: 'same-origin' });
    if (!res.ok) throw new Error(`Couldn't load ${path} (${res.status})`);
    return res.json();
  }

  async function bootstrap() {
    const [draft, library, themes, flooring, boundaries, controls] = await Promise.all([
      req(url('draftUrl')),
      json(url('libraryUrl')), json(url('themesUrl')), json(url('flooringUrl')),
      json(url('boundariesUrl')), json(url('controlsUrl')),
    ]);
    state.doc = draft.doc;
    state.revision = draft.revision;
    state.status = draft.status;
    const project = BDHAdapter.toFps(draft.doc, 'Floor plan');
    project.savedAt = String(draft.revision);
    return {
      project,
      library: BDHAdapter.filterLibrary(library),
      themes: BDHTheme.themes(themes),
      flooring, boundaries: BDHAdapter.filterBoundaries(boundaries), controls,
      timeZone: null, mode: 'bdh', version: 'bdh', haConfigured: true,
    };
  }

  /* BDH: a save that hasn't answered by its deadline is abandoned and
   * marked `timeout`; whether it landed is for `reconcile` to find out. */
  const timing = { saveDeadlineMs: 15000, retryBaseMs: 1000, retryMaxMs: 30000 };

  async function saveProject(project) {
    let doc;
    try {
      const ents = (window.Store && Store.S && Store.S.entities) || [];
      const guess = new Map(ents.map((e) => [e.entity_id, e.icon]));
      doc = BDHAdapter.fromFps(project, state.doc, { guessIcon: (eid) => guess.get(eid) || null });
    } catch (e) {
      if (e instanceof BDHAdapter.Problem) { const err = new Error(e.message); err.status = 422; throw err; }
      throw e;
    }
    if (state.doc && JSON.stringify(doc) === JSON.stringify(state.doc)) {
      // Nothing changed: don't write (a no-op save leaves the draft as it was).
      return { savedAt: String(state.revision) };
    }
    let r;
    const ac = new AbortController();
    let late = false;
    const timer = setTimeout(() => { late = true; ac.abort(); }, timing.saveDeadlineMs);
    try {
      r = await req(url('draftUrl'), {
        method: 'PUT', body: JSON.stringify({ base_revision: state.revision, doc }), signal: ac.signal,
      });
    } catch (e) {
      e.doc = doc;  // the validator's paths point into this one, not the last saved
      if (late) e.timeout = true;
      throw e;
    } finally {
      clearTimeout(timer);
    }
    state.doc = doc;
    state.revision = r.revision;
    state.status = r.status;
    return { savedAt: String(r.revision) };
  }

  /* Keys in a fixed order, so a document read back compares equal to the
   * one sent whatever order the store keeps them in. */
  function canon(v) {
    if (Array.isArray(v)) return '[' + v.map(canon).join(',') + ']';
    if (v && typeof v === 'object') return '{' + Object.keys(v).sort().map((k) => JSON.stringify(k) + ':' + canon(v[k])).join(',') + '}';
    return JSON.stringify(v === undefined ? null : v);
  }

  /* After a save that timed out: did it land? Reads the draft back.
   * 'resend' (the draft is still at our base), 'landed' (it holds what we
   * sent; adopted as the new base) or 'stale' (someone else wrote it). */
  async function reconcile(doc) {
    const d = await req(url('draftUrl'), { signal: AbortSignal.timeout(timing.saveDeadlineMs) });
    if (d.revision === state.revision) return 'resend';
    if (canon(d.doc) === canon(doc)) {
      state.doc = doc;
      state.revision = d.revision;
      if (d.status) state.status = d.status;
      return 'landed';
    }
    return 'stale';
  }

  function unavailable(name) {
    return () => Promise.reject(new Error(`${name} isn't part of the BDH editor`));
  }

  return {
    state,
    req,
    url,
    bootstrap,
    saveProject,
    reconcile,
    timing,
    clientId: () => 'bdh',
    project: unavailable('project'),
    entities: async () => {
      const r = await req(url('entitiesUrl'));
      /* BDH: whether HA answered decides if an unmatched link is "missing". */
      state.haOk = r.ha_ok !== false;
      return { entities: r.entities || [], people: [], error: r.ha_ok === false ? "Home Assistant didn't answer" : null };
    },
    states: async () => ({ states: {} }),
    sunAt: unavailable('sunAt'),
    sun: unavailable('sun'),
    saveLibrary: unavailable('saveLibrary'),
    saveThemes: unavailable('saveThemes'),
    saveFlooring: unavailable('saveFlooring'),
    saveBoundaries: unavailable('saveBoundaries'),
    saveControls: unavailable('saveControls'),
    help: unavailable('help'),
    helpTopic: unavailable('help'),
    helpSearch: unavailable('help'),
    helpIndex: unavailable('help'),
    fixtures: unavailable('fixtures'),
    loadFixture: unavailable('fixtures'),
    importUpload: unavailable('import'),
    dashboardDiscover: unavailable('dashboard'),
    dashboardReopen: unavailable('dashboard'),
    dashboardPreview: unavailable('dashboard'),
    dashboardInstall: unavailable('dashboard'),
    exportBundle: unavailable('export'),
  };
}());
