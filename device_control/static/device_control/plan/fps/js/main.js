/* Bootstrap and wiring.
 *
 * Modified by BlackDiamondHub (see ../FORK.md): the live-update stream, the
 * sun, lighting, logic, dashboard, import/export, help, theme and benchmark
 * controls are gone; saving goes to the BDH draft through api.js, a stale
 * save is reported instead of merged, BDHEditor (bdh-editor.js) owns the
 * top bar, and autosave waits for a drag to finish. */
(function () {
  'use strict';

  UINavigation.bind(document);
  const S = Store.S;
  const $ = (id) => document.getElementById(id);
  /* BDH: a control this build doesn't ship is simply not wired. */
  const on = (id, type, fn) => { const el = $(id); if (el) el.addEventListener(type, fn); };
  let saveTimer = null;
  let saveHeld = false;
  let inFlight = false, again = false;
  /* BDH: save failures. `ackSeq` is the last edit the server acknowledged;
   * `uncertain` the document of a save that ran past its deadline. */
  let ackSeq = 0, uncertain = false, failures = 0, retryTimer = null;
  /* BDH: a real conflict (the draft holds something this editor never sent).
   * Kept apart from the indicator: edits after it stay local, with no
   * saves, until the page is reloaded. */
  let conflict = false;
  /* BDH: a save of ours whose outcome is unknown (it may still land). The
   * editor is not clean while one is: the next save goes fenced (api.js)
   * so that it can't. */
  const inDoubt = () => !!(API.unknownSaves && API.unknownSaves().length);
  if (window.Canvas && Canvas.onRelease) Canvas.onRelease(() => { if (saveHeld) { saveHeld = false; save(); } });

  /* ---------- saving, and saying so ----------
   *
   * Autosave and a dirty flag both existed; what did not was any answer to
   * "do I have to press this?". The state lived in a 12px grey span at the far
   * left of the top bar — several controls away from the button it describes,
   * and inside the group that collapses into the ⋯ drawer on a tablet — while
   * the button itself looked identical from load to unload.
   *
   * So the state goes ON the button, which is where the question is asked, and
   * `disabled` carries the answer: a Save you cannot press is a Save you do not
   * need to press. The span keeps the one thing a button cannot say — WHEN it
   * last saved.
   *
   * Four states, and `error` is the one that matters most: an autosave that
   * failed silently is worse than no autosave, because the dirty flag is the
   * only thing standing between you and a closed tab. */
  const SAVE_UI = {
    clean: { label: 'Saved', disabled: true, cls: '' },
    dirty: { label: 'Save', disabled: false, cls: 'primary' },
    saving: { label: 'Saving…', disabled: true, cls: 'primary saving' },
    error: { label: 'Retry save', disabled: false, cls: 'danger' },
    stale: { label: 'Reload', disabled: true, cls: 'danger' },
    retrying: { label: 'Retrying…', disabled: false, cls: 'danger' },
  };
  let saveState = 'clean';
  let savedAt = null;

  function setSaveState(next) {
    saveState = next;
    if (conflict && next !== 'stale') next = 'stale';
    S.dirty = next === 'dirty' || next === 'error' || next === 'stale' || next === 'retrying';
    /* BDH: the top bar (bdh-editor.js) shows the state in the design's words. */
    if (window.BDHEditor) BDHEditor.saveState(next);
  }

  /* Edits are counted so a save can tell whether it wrote the CURRENT document.
   * Marking the project clean after an await was always slightly wrong — an
   * edit made while the request was in flight is not in what the server just
   * stored — but it was invisible while the button never changed. Disabling
   * Save on the strength of it would turn that into "I typed something and the
   * editor says there is nothing to save", so the count is checked. */
  let editSeq = 0;

  /* Kept as the old name so every existing caller reads the same. */
  function markSaved(saved) {
    if (saved) { savedAt = new Date(); ackSeq = editSeq; }
    else editSeq++;
    setSaveState(saved ? 'clean' : 'dirty');
  }

  /* Whether the editor saves on its own. A house belongs to whoever is editing
   * it, not to one browser: two people on one plan should not disagree about
   * whether their edits are being written, so this lives on the PROJECT rather
   * than in localStorage the way `advanced` deliberately does. */
  function autosaveOn() {
    return ((S.project || {}).dashboard || {}).autosave !== false;
  }

  /* Autosave, debounced. The explicit Save button exists anyway: an autosave
   * that is the ONLY way to persist leaves you guessing whether your last edit
   * made it, which is exactly the anxiety this tool is supposed to remove. */
  function scheduleSave() {
    clearTimeout(saveTimer);
    if (!autosaveOn() || conflict || saveState === 'stale') return;
    /* BDH: short, so the status settles to Draft saved about a second after an edit. */
    saveTimer = setTimeout(save, 600);
  }

  async function save() {
    clearTimeout(saveTimer);
    clearTimeout(retryTimer);
    retryTimer = null;
    if (conflict || saveState === 'stale') return;
    /* BDH: not mid-drag (the project holds live, uncommitted positions);
     * Canvas calls back when the drag commits or is dropped. */
    if (window.Canvas && Canvas.busy && Canvas.busy()) { saveHeld = true; return; }
    /* A save already in flight must not be joined by a second one: the two
     * would race to write the same document and the loser's toast would fire
     * over a state that had already moved on.
     * BDH: tracked on its own, not by the indicator: an edit made while a
     * save is in flight sets the indicator back to dirty, and the guard
     * went with it (an undo mid-drag sent the move and its reversal
     * together on the same revision). The next save goes once this one
     * has answered. */
    if (inFlight) { again = true; return; }
    const sentAt = editSeq;
    inFlight = true;
    setSaveState('saving');
    /* A snapshot, not the live object: an edit made while the request is in
     * flight must not be recorded as already on the server. */
    const sent = JSON.parse(JSON.stringify(S.project));
    let ok = false;
    /* BDH: whether the server has caught up with the edit made by `upTo`
     * (a save of ours found on the server); saves again if newer edits
     * remain. */
    const caughtUp = (upTo, project, savedAtRev) => {
      if (project) Store.setSynced(Object.assign(project, { savedAt: savedAtRev }));
      failures = 0;
      if (upTo > ackSeq) ackSeq = upTo;
      ok = true;
      if (editSeq === ackSeq && !inDoubt()) markSaved(true);
      else { savedAt = new Date(); setSaveState('dirty'); }
    };
    /* BDH: the draft was written since our base. If it holds a payload of
     * ours (one whose outcome we never heard), it's ours: adopt it and go
     * on. Only a real mismatch is a conflict. */
    const settle = async () => {
      const v = await API.reconcile();
      if (v.verdict === 'landed') { caughtUp(v.meta ? v.meta.seq : 0, v.meta && v.meta.project, String(API.state.revision)); return true; }
      if (v.verdict === 'stale') { const e = new Error('The draft was changed elsewhere'); e.status = 409; e.conflict = true; throw e; }
      return false;   // 'resend': nothing of ours landed (yet)
    };
    try {
      /* BDH: the last save ran past its deadline. Find out whether it
       * landed before sending anything on top of it. */
      if (uncertain) {
        uncertain = false;
        if (await settle()) return;
      }
      let r;
      try {
        r = await API.saveProject(sent, S.synced && S.synced.savedAt, { seq: sentAt, project: sent });
      } catch (e) {
        if (e.status !== 409 || e.conflict) throw e;
        // A save of ours that landed late (after a read-back, or with its
        // answer lost) moved the revision on: check before calling it a conflict.
        if (await settle()) return;
        throw Object.assign(new Error('The draft is still at our base after a 409'), { status: 503 });
      }
      caughtUp(sentAt, sent, r && r.savedAt);
    } catch (e) {
      /* Written elsewhere since this tab loaded it: merge this tab's edits onto
       * the newer project and save THAT (adoptMerged schedules it), rather than
       * overwriting what an assistant or another tab just did. */
      /* BDH: a draft saved elsewhere since this tab loaded is not merged;
       * the top bar offers a reload instead (bdh-editor.js). A 409 is first
       * checked against the payloads this editor sent (above); a real
       * conflict is never retried and stops autosave until a reload. A
       * network error, a 5xx or a timeout keeps the work and retries with
       * backoff; a timeout is checked against the server first. Anything
       * else (a 4xx the validator gave) waits for the next edit or Retry. */
      if (e.timeout) uncertain = true;
      if (e.status === 409) {
        conflict = true;
        setSaveState('stale');
        if (window.BDHEditor) BDHEditor.saveFailed(e);
      } else if (e.timeout || !e.status || e.status >= 500) {
        failures++;
        setSaveState('retrying');
        const t = API.timing || {};
        const wait = Math.min((t.retryBaseMs || 1000) * 2 ** (failures - 1), t.retryMaxMs || 30000);
        retryTimer = setTimeout(save, wait);
        if (failures === 1 && window.BDHEditor && BDHEditor.saveRetrying) BDHEditor.saveRetrying(e);
      } else {
        setSaveState('error');
        if (window.BDHEditor) BDHEditor.saveFailed(e);
        else Panels.toast('Could not save: ' + e.message, true);
      }
    } finally {
      inFlight = false;
      const wanted = again;
      again = false;
      if (ok && !conflict && (editSeq !== ackSeq || inDoubt())) { if (wanted) save(); else scheduleSave(); }
    }
  }

  /* BDH: an edit the server hasn't acknowledged yet, whatever the
   * indicator says (it reads "Saving…", not dirty, while one is in flight).
   * Close and leaving the page are guarded by this. */
  function unsaved() { return editSeq !== ackSeq || inDoubt(); }

  async function loadStates() {
    try {
      const res = await API.states();
      S.states = res.states || {};
      if (S.view.live) Canvas.paint();
    } catch { /* offline is fine — markers just draw in their unavailable style */ }
  }

  /* ---------- what every command actually does ----------
   *
   * `input-actions.js` says what the commands ARE, what they are called and
   * which keys ask for them; this says what they do. Keys, the shortcut bar
   * and the shortcuts dialog all arrive here, so a command cannot be bound to
   * a key and missing from the buttons, or listed in the dialog and wired to
   * nothing. The suite checks the two halves line up. */
  const RUN = {
    notes: () => NotesUI.list(),
    'note-add': context => NotesUI.edit(null, context),
    'note-edit': context => NotesUI.edit(context.id),
    'note-done': context => NotesUI.done(context.id),
    'note-delete': context => NotesUI.remove(context.id),
    'note-clear': () => NotesUI.clearListed(),
    'delete-with-notes': () => Canvas.deleteSelected({ withNotes: true }),
    properties: () => Canvas.inspect(),
    'select-behind': target => NotesUI.select(target),
    'layer-forward': () => NotesUI.reorder(1),
    'layer-backward': () => NotesUI.reorder(-1),
    'copy-item': () => NotesUI.copy(),
    'paste-item': context => NotesUI.paste(context),
    'turn-left': () => Canvas.nudgeRotation(-90),
    'turn-right': () => Canvas.nudgeRotation(90),
    'opening-shut': () => NotesUI.openingPosition(0),
    'opening-part': () => NotesUI.openingPosition(50),
    'opening-open': () => NotesUI.openingPosition(100),
    'wall-width': target => NotesUI.wall(target, false),
    'wall-material': target => NotesUI.wall(target, true),
    'tool-select': () => Store.setTool('select'),
    'tool-rect': () => Store.setTool('rect'),
    'tool-poly': () => Store.setTool('poly'),
    'tool-aperture': () => Store.setTool('aperture'),
    'tool-pan': () => Store.setTool('pan'),

    escape: () => {
      if (NotesUI.close()) return;
      if (!$('modal').hidden) { Panels.closeModal(); return; }
      if (closeOverlays()) return;
      Canvas.cancelPoly();
      if (S.armed) Store.arm(null);
      else Store.select(null);
    },
    multi: () => Store.setMultiSelect(!S.view.multiSelect),

    'nudge-left': (ev) => Canvas.nudgePosition(-step(ev), 0),
    'nudge-right': (ev) => Canvas.nudgePosition(step(ev), 0),
    'nudge-up': (ev) => Canvas.nudgePosition(0, -step(ev)),
    'nudge-down': (ev) => Canvas.nudgePosition(0, step(ev)),
    'rotate-left': (ev) => Canvas.nudgeRotation(ev && ev.shiftKey ? -45 : -15),
    'rotate-right': (ev) => Canvas.nudgeRotation(ev && ev.shiftKey ? 45 : 15),
    smaller: () => Canvas.nudgeSize(1 / 1.15),
    bigger: () => Canvas.nudgeSize(1.15),
    duplicate: () => Canvas.duplicateSelected(),
    /* BDH: while drawing an outline, Backspace (or Delete) takes back its
     * last corner and is always used up there, even with none left. */
    delete: () => { if (S.tool === 'poly') { if (Canvas.popPolyPoint) Canvas.popPolyPoint(); } else Canvas.deleteSelected(); },

    undo: () => { Store.undo() || Panels.toast('Nothing to undo'); },
    redo: () => { Store.redo() || Panels.toast('Nothing to redo'); },
    save,
    'finish-poly': () => Canvas.finishPoly(),

    'zoom-fit': () => Canvas.fit(),
    'zoom-out': () => Canvas.zoomStep(1 / 1.2),
    'zoom-in': () => Canvas.zoomStep(1.2),
    'shortcut-bar': () => showQuickBar(!quickBarOn),
    shortcuts: () => Panels.shortcutsDialog(),
  };

  /* Arrows move a few inches, Shift a whole foot — the same 4x-ish ratio the
   * rotate and resize nudges use. A button has no Shift, so it gets the small
   * step, which is the one you want when you are tapping repeatedly. */
  const step = (ev) => (ev && ev.shiftKey ? 1 : 0.25);

  /* Whether a BUTTON for this command should be live. A key press never asks:
   * pressing Delete with nothing selected has always been a no-op. A button
   * that looks pressable and does nothing is a different thing entirely. */
  const ENABLED = {
    undo: () => Store.canUndo(),
    redo: () => Store.canRedo(),
    selection: () => !!(S.selection || S.multi.length),
    poly: () => S.tool === 'poly',
  };
  const actionEnabled = (a) => (a.needs ? ENABLED[a.needs]() : true);

  function runAction(id, ev) {
    const fn = RUN[id];
    if (fn) fn(ev);
  }
  NotesUI.init(runAction);

  /* ---------- the shortcut bar ----------
   *
   * A tablet has no keyboard, so every key this editor answers to is a key
   * somebody cannot press: no Ctrl+Z to take back the room they just dragged,
   * no `[` to turn a camera, no arrows to move a marker three inches. The bar
   * is those commands as buttons, off by default on a machine with a keyboard
   * and on by default where the pointer is coarse — and remembered either way,
   * because it is a fact about how somebody works, not about their house. */
  let quickBarOn = false;
  const QUICK_KEY = 'fps.quickbar';
  /* BDH: no shortcut bar (UX: unlabelled glyph buttons). Nudge and turn live
   * in the selected thing's own labelled panel instead. */

  function showQuickBar(on) {
    quickBarOn = !!on;
    $('quickBar').hidden = !quickBarOn;
    $('btnQuickBar').setAttribute('aria-expanded', String(quickBarOn));
    $('btnQuickBar').setAttribute('aria-pressed', String(quickBarOn));
    try { window.localStorage.setItem(QUICK_KEY, quickBarOn ? '1' : '0'); } catch (e) { /* this session only */ }
  }

  function buildQuickBar() {
    const bar = $('quickBar');
    const h = Panels.h;
    const parts = [];
    for (const [, list] of InputActions.groups(InputActions.quick())) {
      const group = h('div', { class: 'quick-group' });
      for (const a of list) {
        const keys = (a.keys || []).join(' or ');
        const btn = h('button', {
          class: 'quick-btn', type: 'button', 'data-action': a.id,
          title: a.label + (keys ? '  (' + keys + ')' : ''), 'aria-label': a.label,
        });
        /* A tool's icon is CLONED from the rail rather than drawn again here.
         * Two drawings of the Select arrow is one drawing that goes stale. */
        const icon = a.tool ? document.querySelector('.tool[data-tool="' + a.tool + '"] svg') : null;
        const glyph = a.glyph || a.label;
        if (icon) btn.appendChild(icon.cloneNode(true));
        else btn.appendChild(h('span', { class: 'quick-glyph' + (glyph.length > 1 ? ' word' : '') }, glyph));
        btn.addEventListener('click', () => runAction(a.id));
        group.appendChild(btn);
      }
      parts.push(group);
    }
    bar.replaceChildren(...parts);
    syncQuickBar();
  }

  function syncQuickBar() {
    for (const btn of $('quickBar').querySelectorAll('.quick-btn')) {
      const a = InputActions.byId(btn.dataset.action);
      if (!a) continue;
      btn.disabled = !actionEnabled(a);
      const pressed = a.tool ? (S.tool === a.tool && !S.armed)
        : a.id === 'multi' ? S.view.multiSelect : null;
      if (pressed === null) btn.removeAttribute('aria-pressed');
      else btn.setAttribute('aria-pressed', String(pressed));
    }
  }

  /* ---------- drawers ----------
   *
   * Below `--narrow` the rail and the inspector stop being columns and become
   * overlays; above it these classes mean nothing and the CSS ignores them.
   * One at a time, because two open at once on a 768 px screen is no plan at
   * all. */
  const OVERLAYS = [['rail-open', 'btnRail'], ['insp-open', 'btnInspector']];  /* BDH: no ⋯ drawer */

  function setOverlay(which) {
    for (const [cls, btn] of OVERLAYS) {
      const on = cls === which;
      document.body.classList.toggle(cls, on);
      if ($(btn)) $(btn).setAttribute('aria-expanded', String(on));
    }
    $('scrim').hidden = !which;
  }

  function toggleOverlay(which) {
    setOverlay(document.body.classList.contains(which) ? null : which);
  }

  /* Returns whether it had anything to close, so Esc can fall through to
   * deselecting when it did not. */
  function closeOverlays() {
    if (closeMenus()) return true;
    const open = OVERLAYS.some(([cls]) => document.body.classList.contains(cls));
    if (open) setOverlay(null);
    return open;
  }

  /* ---------- File and View menus ----------
   *
   * Plain disclosure menus: a button that shows a panel of ordinary controls
   * (buttons, two ticks, a select). Not `role="menu"` — that role promises
   * arrow-key roving focus over menu items only, and a panel holding a
   * checkbox and a select is a disclosure, which Tab already walks. One open
   * at a time; a click anywhere else, Esc (through closeOverlays above, so it
   * is one Esc per thing open) or running a command closes it. A tick or the
   * theme select leaves it open, because those are settings you may want to
   * flip twice. Below the drawer width the menus lie open inside the ⋯ panel
   * and none of this has anything to do. */
  function openMenu() { return document.querySelector('.tb-menu.open'); }
  function closeMenus(except) {
    let closed = false;
    for (const m of document.querySelectorAll('.tb-menu.open')) {
      if (m === except) continue;
      m.classList.remove('open');
      const btn = m.querySelector('.menu-btn');
      btn.setAttribute('aria-expanded', 'false');
      /* Focus inside a panel that is about to vanish would fall to <body>. */
      if (m.contains(document.activeElement)) btn.focus();
      closed = true;
    }
    return closed;
  }
  function bindMenus() {
    for (const m of document.querySelectorAll('.tb-menu')) {
      const btn = m.querySelector('.menu-btn');
      btn.addEventListener('click', () => {
        const open = !m.classList.contains('open');
        closeMenus(m);
        m.classList.toggle('open', open);
        btn.setAttribute('aria-expanded', String(open));
      });
      m.querySelector('.menu-pop').addEventListener('click', (ev) => {
        if (ev.target.closest('.menu-item')) closeMenus();
      });
    }
    document.addEventListener('pointerdown', (ev) => {
      if (openMenu() && !ev.target.closest('.tb-menu')) closeMenus();
    });
    /* Tabbing out of a menu closes it, like clicking out does. */
    document.addEventListener('focusin', (ev) => {
      const m = openMenu();
      if (m && !m.contains(ev.target)) closeMenus();
    });
  }

  /* BDH: sun, light, logic, dashboard, import/export, help, shortcuts,
   * benchmark, theme, live-state and autosave controls removed. */
  function bindChrome() {
    on('projectName', 'change', (e) => {
      Store.mutate(() => { S.project.name = e.target.value; }, 'rename project');
    });

    document.querySelectorAll('.tool').forEach((btn) => {
      btn.addEventListener('click', () => Store.setTool(btn.dataset.tool));
    });

    on('floorSelect', 'change', (e) => {
      S.activeFloorId = e.target.value;
      Store.select(null);
      Store.emit('floor');
    });
    on('btnAddFloor', 'click', () => Panels.addFloor());

    on('libSearch', 'input', () => Panels.renderLibrary());

    on('btnSave', 'click', save);
    on('modalClose', 'click', () => Panels.closeModal());
    on('modal', 'cancel', (ev) => { ev.preventDefault(); Panels.closeModal(); });
    on('modal', 'click', (ev) => { if (ev.target.id === 'modal') Panels.closeModal(); });

    on('snapToggle', 'change', (e) => { S.view.snap = e.target.checked; });
    on('gridToggle', 'change', (e) => { S.view.showGrid = e.target.checked; Canvas.paint(); });
    on('gridSize', 'change', (e) => { S.view.gridSize = Number(e.target.value); Canvas.paint(); });

    /* Distance/dimension guides are a saved project setting (the "dashboard
     * level" the user asked for), not a per-tab view flag like the grid
     * above — so it goes through Store.mutate and travels with the project. */
    const setGuides = (patch) => Store.mutate(() => {
      S.project.guides = Object.assign({ enabled: true, units: 'ft' }, S.project.guides, patch);
    }, 'guides');
    $('guidesToggle').checked = (S.project.guides || {}).enabled !== false;
    $('guidesUnits').value = (S.project.guides || {}).units || 'ft';
    on('guidesToggle', 'change', (e) => setGuides({ enabled: e.target.checked }));
    on('guidesUnits', 'change', (e) => setGuides({ units: e.target.value }));

    /* Through the same commands the keys use, so the button and the key
     * cannot start meaning different things — and `zoomStep` keeps the middle
     * of the view still instead of walking away from what you were looking
     * at. */
    on('zoomIn', 'click', () => runAction('zoom-in'));
    on('zoomOut', 'click', () => runAction('zoom-out'));
    on('zoomFit', 'click', () => runAction('zoom-fit'));

    on('btnQuickBar', 'click', () => runAction('shortcut-bar'));
    on('btnRail', 'click', () => toggleOverlay('rail-open'));
    on('btnInspector', 'click', () => toggleOverlay('insp-open'));
    on('btnMore', 'click', () => toggleOverlay('more-open'));
    on('scrim', 'click', () => setOverlay(null));
    /* Picking a tool or a type is the end of what the rail was open for. */
    on('tools', 'click', () => setOverlay(null));
    /* Only picking a TYPE closes the drawer — a star or a category header is
     * still working in the list. */
    on('libraryList', 'click', (ev) => { if (ev.target.closest('.lib-item')) setOverlay(null); });
    /* A dialog opened from the ⋯ menu must not open behind it. */
    on('topbarMore', 'click', (ev) => { if (ev.target.closest('.btn:not(.menu-btn), .menu-item')) setOverlay(null); });
    bindMenus();

    /* The columns come back when there is room for them, and a drawer left
     * open would then be a panel floating over its own permanent copy. */
    try {
      const wide = window.matchMedia('(min-width: 901px)');
      const onWide = (e) => { if (e.matches) setOverlay(null); };
      if (wide.addEventListener) wide.addEventListener('change', onWide);
      else if (wide.addListener) wide.addListener(onWide);
    } catch (e) { /* no matchMedia: the drawers simply never appear */ }

    /* One lookup, one dispatch. Every key this editor answers to is declared
     * in `input-actions.js` with the command it asks for, so a key cannot be
     * bound here and missing from the shortcuts dialog, or promised by the
     * dialog and bound to nothing — which is exactly how "Space pans" came to
     * be printed on the Pan tool for a year with no code reading the space
     * bar. Shift is read by the handlers, not by the match: on a nudge or a
     * turn it makes the step bigger rather than asking for something else. */
    window.addEventListener('keydown', (ev) => {
      /* BDH: Preview draws the guest view over the editor; its keys (an
       * arrow on a brightness slider, Space on a pin) are the guest view's,
       * never a nudge, delete or undo of the draft behind it. */
      if (window.BDHShell && BDHShell.previewing && BDHShell.previewing()) return;
      const action = InputActions.matchKey(ev);
      const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName);
      /* Esc is the one key that works from inside a dialog and from inside a
       * text field: it is how you back out of both. */
      if (action && action.anywhere) { ev.preventDefault(); runAction(action.id, ev); return; }
      if (!$('modal').hidden || typing || !action) return;
      /* Ctrl/Cmd+D bookmarks the page, Ctrl+0 resets browser zoom, Delete goes
       * back a page on some setups: in an editor every one of those is the
       * wrong answer, so a matched action always wins the key. */
      ev.preventDefault();
      runAction(action.id, ev);
    });

    window.addEventListener('beforeunload', (ev) => {
      if (!S.leaving && (S.dirty || unsaved() || NotesUI.isEditing())) { ev.preventDefault(); ev.returnValue = ''; }
    });
  }

  /* BDH: no sun or time of day in this build. */
  function showSun() {}

  function syncTools() {
    document.querySelectorAll('.tool').forEach((b) => {
      b.setAttribute('aria-pressed', String(b.dataset.tool === S.tool && !S.armed));
    });
    $('openingOpts').hidden = S.tool !== 'aperture';

    // SVGElement.className is a read-only SVGAnimatedString, not a string —
    // assigning to it throws. Attribute setter is the only way in.
    $('canvas').setAttribute('class', 'tool-' + S.tool);
    syncQuickBar();
  }

  async function boot() {
    let data;
    try {
      data = await API.bootstrap();
    } catch (e) {
      /* `e.message` can echo content the server read from disk (a corrupt
       * project.json's own parse-error text, which some JS engines quote a
       * snippet of the bad JSON into) — not attacker-controlled by a stranger,
       * but a user's own file could still carry `<` /`&` that innerHTML would
       * parse as markup instead of showing verbatim. textContent never does. */
      const p = document.createElement('p');
      p.style.cssText = 'padding:40px;font:15px system-ui';
      p.textContent = `The floor plan editor couldn't load the plan: ${e.message}`;
      document.body.replaceChildren(p);
      return;
    }

    try { S.lightPref = localStorage.getItem('fps.editor.light') === 'live' ? 'live' : 'neutral'; } catch (e) { S.lightPref = 'neutral'; }
    try { const q = localStorage.getItem('fps.editor.quality'); S.qualityPref = Quality.TIERS.includes(q) ? q : 'auto'; } catch (e) { S.qualityPref = 'auto'; }
    S.project = data.project;
    /* The house's time zone, from Home Assistant; null means this browser's.
     * The slider's hours and the sun's times are the house's. */
    S.timeZone = (data.timeZone && SunModel.validZone(data.timeZone)) || null;
    Store.setSynced(data.project);
    S.library = data.library;
    S.themes = data.themes;
    S.flooring = data.flooring;
    S.boundaries = data.boundaries;
    S.controls = data.controls;
    S.meta = { mode: data.mode, version: data.version, haConfigured: data.haConfigured };

    if (!S.project.floors || !S.project.floors.length) {
      S.project.floors = [{
        id: 'ground', name: 'Ground Floor', level_ft: 0, icon: 'mdi:floor-plan',
        extent: { w: 40, h: 40 }, grid: { size: 0.5, snap: true, reference: null },
        rooms: [], apertures: [], items: [],
      }];
    }
    S.activeFloorId = S.project.floors[0].id;
    S.project.activeTheme = S.project.activeTheme || S.themes.active || Object.keys(S.themes.themes)[0];
    if ($('projectName')) $('projectName').value = S.project.name || 'My House';

    /* The Opening tool's type list. Doors first, because that is what people
     * come looking for — the previous version always placed a plain door and
     * left you to change it in the inspector afterwards, which meant nothing on
     * screen ever said the tool could place a window. */
    const opTypes = Object.entries((S.boundaries && S.boundaries.openingTypes) || {});
    const doorsFirst = opTypes.sort((a, b) => {
      /* A plain door outranks the rest of its own group so it lands as the
       * default: alphabetical within doors would open the tool on "Bi-fold". */
      const rank = (k) => (k === 'door' ? 0 : /^door/.test(k) ? 1 : /window|glaz|clerestory|skylight/.test(k) ? 2 : 3);
      return rank(a[0]) - rank(b[0]) || String(a[1].label).localeCompare(String(b[1].label));
    });
    $('openingType').replaceChildren(...doorsFirst.map(([k, t]) => {
      const o = document.createElement('option');
      o.value = k; o.textContent = t.label || k;
      return o;
    }));
    S.openingType = doorsFirst.length ? doorsFirst[0][0] : 'door';
    $('openingType').value = S.openingType;
    $('openingType').addEventListener('change', (ev) => { S.openingType = ev.target.value; });

    Canvas.init({
      onStatus: ({ x, y, room }) => {
        $('coordReadout').textContent = `${x.toFixed(2)}, ${y.toFixed(2)} ft`;
        $('roomReadout').textContent = room || '';
      },
      /* Double-tapping something on a touch screen asks to see it. Where the
       * inspector is a permanent column there is nothing to do — it is already
       * showing what was tapped — so this only means anything in drawer mode,
       * and `setOverlay` is a no-op above the breakpoint by construction. */
      onInspect: () => { if (document.body.clientWidth <= 900) setOverlay('insp-open'); },
    });

    Store.on((reason) => {
      if (reason === 'project' || reason === 'remote') {
        $('guidesToggle').checked = (S.project.guides || {}).enabled !== false;
        $('guidesUnits').value = (S.project.guides || {}).units || 'ft';
      }
      if (reason === 'project' || reason === 'floor' || reason === 'remote') { Canvas.paint(); Panels.renderInspector(); }
      if (reason === 'floor') Canvas.refit();
      if (reason === 'floor' || reason === 'remote') Panels.renderFloors();
      if (reason === 'selection') { Canvas.drawSelection(); Panels.renderInspector(); }
      if (reason === 'tool') { syncTools(); Panels.renderLibrary(); }
      if (reason === 'view') $('zoomLabel').textContent = Math.round(S.view.zoom * 100) + '%';
      /* Undo, Delete and the nudges are only live when there is something to
       * undo or something selected, and every one of those changes with an
       * event above. A button that looks pressable and is not is worse than no
       * button at all — especially where it is the only way to reach the
       * command. */
      syncQuickBar();
      if (reason === 'project' || reason === 'floor' || reason === 'remote') showSun();
      if (reason === 'project') {
        markSaved(false); scheduleSave();
        // Keep the theme select a pure function of the project. Undo can change
        // the active theme too, and a dropdown showing the previous one is a lie.
        Panels.applyUiTheme(); Panels.renderThemePicker();
      }
      if (reason === 'remote') {
        // The project just arrived from elsewhere (an MCP tool call, most
        // likely) already saved — reflect it without re-triggering a save.
        if ($('projectName')) $('projectName').value = S.project.name || 'My House';
        Panels.applyUiTheme(); Panels.renderThemePicker();
        markSaved(true);
      }
    });

    bindChrome();
    buildQuickBar();
    showQuickBar(quickBarOn);
    Panels.renderAll();
    syncTools();
    Canvas.paint();
    Canvas.fit();
    showSun();
    markSaved(true);

    /* Entity list is best-effort: with no HA credentials the picker still opens
     * and you can type an id by hand, which is what makes the editor usable
     * completely offline. */
    try {
      const res = await API.entities();
      S.entities = res.entities || [];
      S.people = res.people || [];
      if (res.error) Panels.toast(`Entity list unavailable (${res.error}) — you can still type entity ids.`, true);
    } catch { /* handled above */ }
    if (window.BDHEditor) BDHEditor.ready();
  }

  /* BDH: no live-update stream (api/project/stream); a stale save is
   * reported by the server's 409 instead. */

  window.FPSMain = { runAction, setOverlay, unsaved };
  boot();
}());
