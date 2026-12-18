/* Modified by BlackDiamondHub (see ../FORK.md): dragged furniture sits flush
 * against a wall's inner face (BDHSnap.hug in bdh-editor.js); moves follow
 * the pointer freely and carry a room's doors, windows, pins and furniture;
 * corner drags keep doors and windows on their walls; pointer reads use the
 * painted frame; autosave holds during a drag; Fit frames content or an
 * empty floor's origin in the uncovered pane. */
/* The drawing surface.
 *
 * Paint is one-way: scene = PlanScene.build(...), then every primitive becomes
 * an SVG element. Interaction never mutates the DOM directly — it mutates the
 * project and repaints. That keeps "what is on screen" a pure function of the
 * project, which is why undo can be a snapshot restore and nothing has to
 * remember how to un-draw anything.
 *
 * Zoom scales the ELEMENT (width/height) while the viewBox stays in scene
 * units, so every coordinate in this file is scene-space and hit-testing never
 * has to unwind a transform.
 */
window.Canvas = (function () {
  'use strict';

  /* The drag-and-drop MIME type a library button's dragstart sets — see
   * panels.js's renderLibrary(). Must match exactly; it is not read from a
   * shared constant because these are two <script> globals, not modules. */
  const FPS_DND_TYPE = 'application/x-fps-type';

  const NS = 'http://www.w3.org/2000/svg';
  const S = Store.S;
  let svg, wrap, scene = null, onStatus = () => {}, onInspect = () => {};

  /* Every pointer currently down on the canvas, in client coordinates. One is
   * a drag; TWO is a pinch, and there is no other way to say "zoom" on a
   * screen with no wheel, no Ctrl key and no status bar within reach of the
   * thumb already holding the tablet. `touch-action: none` on the canvas hands
   * us every touch, so if this file does not implement a gesture the device
   * simply does not have it. */
  const pointers = new Map();
  let gesture = null;            // { dist, mid, zoom } while two fingers are down
  /* Where the current press went down, recorded before anything else looks at
   * it. Kept OUTSIDE the drag record on purpose: the tap threshold and the
   * double-tap both need it even when no drag was started at all, and a drag
   * that fails half-way through being built — `setPointerCapture` throws if the
   * pointer has already gone — would otherwise take the origin with it. */
  let press = { x: 0, y: 0, t: 0, target: null };
  let spaceHeld = false;         // hold Space to pan, the way every editor does
  let lastTap = null;            // for the touch double-tap that opens the inspector

  /* Which kind of pointer was last used, NOT which kind the device has. A
   * Surface has both: a mouse plugged into a tablet should get the small
   * precise handles it can hit, and the same machine ten seconds later under a
   * finger should get the fat ones. A media query answered once at load cannot
   * say that; the events can. */
  let pointerKind = 'mouse';
  const touching = () => pointerKind === 'touch';
  /* Screen pixels. A finger covers about 9 mm and lands where it looked, not
   * where it was: the handle has to be bigger and the "did this move or was it
   * a tap" threshold has to be looser, or every tap smears whatever it hit. */
  /* BDH (touch targets): handles show at about 24 px under a finger and
   * 16 px under a mouse, and every one is grabbed by a 48 px box. */
  const HANDLE_PX = () => (touching() ? 24 : 16);
  const KNOB_PX = () => (touching() ? 12 : 8);
  const HIT_PX = 48;
  /* The invisible 48 px target a handle is grabbed by; the visible handle
   * is drawn after it with pointer-events off. */
  function hitBox(g, x, y, style) {
    const s = HIT_PX / (S.view.zoom || 1);
    const r = el('rect', { x: x - s / 2, y: y - s / 2, width: s, height: s, fill: 'transparent', class: 'handle-hit', style });
    g.appendChild(r);
    return r;
  }
  const SLOP_PX = () => (touching() ? 9 : 3);

  function setPointerKind(type) {
    const kind = type === 'touch' ? 'touch' : 'mouse';
    if (kind === pointerKind) return;
    pointerKind = kind;
    if (S.selection || S.multi.length) drawSelection();
  }

  const el = (tag, attrs, text) => {
    const n = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === undefined || v === null) continue;
      /* A blend mode only works as CSS; as an attribute it is ignored. */
      if (PlanScene.STYLE_ONLY.has(k)) n.style.setProperty(k, v); else n.setAttribute(k, v);
    }
    if (text !== undefined) n.textContent = text;
    return n;
  };

  function nodeToEl(n) {
    const e = el(n.tag, n.attrs, n.text);
    for (const c of n.children || []) e.appendChild(nodeToEl(c));
    return e;
  }

  /* ---------- coordinates ---------- */

  function toScene(ev) {
    const r = svg.getBoundingClientRect();
    const z = S.view.zoom;
    return { x: (ev.clientX - r.left) / z, y: (ev.clientY - r.top) / z };
  }

  function toFeet(pt) {
    const P = projector();
    return { x: P.invX(pt.x), y: P.invY(pt.y) };
  }

  function feetAt(ev, doSnap) {
    const f = toFeet(toScene(ev));
    return doSnap === false ? f : { x: Store.snap(f.x), y: Store.snap(f.y) };
  }

  /* ---------- painting ---------- */

  /* The plan as a stack, as the dashboard card draws it (PlanScene.slicePlan):
   * the floors, the daylight canvas, the walls and furniture, the night
   * canvas (light-canvas.js), and #canvas itself on top with the hit targets
   * and the overlay, so every listener and every query stays where it was.
   * Made on first paint, not at load: this file is also evaluated where
   * PlanScene is not there yet. */
  let stack = null, lower = null, light = null, lightScene = null, canvasOk;

  /* The editor's drawing quality (quality.js): the View menu's choice, or
   * auto from this device's signals. No watchdog: a drag repaints every
   * frame on purpose, and would step any device down. */
  function quality() {
    const sig = Quality.signalsOf(typeof navigator !== 'undefined' ? navigator : {}, window);
    if (!quality.q || quality.pref !== S.qualityPref) {
      quality.q = Quality.resolve(sig, S.qualityPref);
      quality.pref = S.qualityPref;
      /* A new level draws afresh: low never redraws for a zoom, so the old
       * canvas would otherwise be kept at the old resolution. */
      if (light) for (const h of Object.values(light)) h.reset();
    }
    return quality.q;
  }

  function canvasLight() {
    if (canvasOk === undefined) {
      try { canvasOk = typeof LightCanvas !== 'undefined' && !!document.createElement('canvas').getContext('2d'); }
      catch (e) { canvasOk = false; }
    }
    return canvasOk;
  }

  /* The wrapper, the lower SVGs and the light canvases, put round #canvas once. */
  function ensureStack() {
    if (stack && stack.contains(svg)) return;
    stack = document.createElement('div');
    stack.id = 'canvasStack';
    const lowerSvg = (key) => {
      const s = document.createElementNS(NS, 'svg');
      s.setAttribute('class', `canvas-under canvas-${key}`);
      s.setAttribute('aria-hidden', 'true');
      return s;
    };
    lower = { under: lowerSvg('under'), mid: lowerSvg('mid') };
    /* The light canvases, as the card has them (LightCanvas.host): each with
     * a coarse whole-plan copy under the sharp one, so scrolling never shows
     * a strip without its light, and, blended, the night's tints on their own. */
    light = {
      day: LightCanvas.host(() => document.createElement('canvas'), () => paintLight(), 'day'),
      night: LightCanvas.host(() => document.createElement('canvas'), () => paintLight(), 'night'),
    };
    for (const h of Object.values(light)) for (const c of h.elements) c.classList.add('canvas-light');
    svg.parentNode.insertBefore(stack, svg);
    stack.append(lower.under, ...light.day.elements, lower.mid, ...light.night.elements, svg);
  }

  /* The light canvases, drawn when the light changed or when what is on
   * screen has left what they were drawn for: half the shown resolution, over
   * the whole plan while that fits, else over the visible part and a margin.
   * Zooming stretches them (they are placed in percent) until the next paint.
   * If the browser gives no canvas, the plan goes back to its SVG night. */
  function paintLight() {
    if (!light) return;
    const L = lightScene && lightScene.light;
    if (!L) { for (const h of Object.values(light)) h.clear(); return; }
    const z = S.view.zoom || 1;
    const dpr = Math.min(3, window.devicePixelRatio || 1);
    const r = svg.getBoundingClientRect(), w = wrap.getBoundingClientRect();
    const visible = r.width ? [
      Math.max(0, (w.left - r.left) / z), Math.max(0, (w.top - r.top) / z),
      Math.min(L.width, (w.right - r.left) / z), Math.min(L.height, (w.bottom - r.top) / z)] : null;
    const q = quality();
    const o = { unitPx: z * dpr, fraction: q.fraction, maxPx: q.maxPx, rezoom: q.rezoom, soft: q.soft, fade: q.fade, visible };
    if (Object.values(light).map((h) => h.paint(L, o)).includes('failed')) {
      canvasOk = false;
      requestPaint();
    }
  }

  /* One paint per frame while something is being dragged.
   *
   * A drag used to rebuild the scene on every pointermove, and a pen or a
   * fast mouse can deliver several of those inside one frame; all but the
   * last were drawn and thrown away before the screen ever showed them.
   * `requestPaint()` asks for the next frame instead, and `paint()` itself
   * stays synchronous for everything that needs the scene current right now
   * (and cancels a frame already asked for). A press or release flushes a
   * paint still pending, so what it hits is what is on screen. */
  let paintFrame = 0;
  let nextFrame = null;

  function requestPaint() {
    nextFrame = null;
    if (!paintFrame) paintFrame = requestAnimationFrame(() => { paintFrame = 0; paint(); });
  }

  function flushPaint() { if (paintFrame) paint(); }

  /* BDH: the projection of the frame on screen now. Upstream answered with
   * the NEXT paint's projection while a paint was pending, but the screen
   * side of every conversion (the SVG's bounds) is still the painted frame's:
   * when the frame grew mid-drag the two disagreed and a pointer at -4 ft
   * read as -8. One painted frame for both; paint() shifts the scroll when
   * the frame grows, so what is under the pointer stays put. */
  function projector() {
    return scene.projector;
  }

  /* BDH: the board the floor is drawn on, in feet: what is drawn (or, on an
   * empty floor, the patch where the first room goes) with the same margin
   * on every side, one pane wide and one pane high at the current zoom, so
   * Fit can centre the drawing anywhere in the pane with the scrollbars in
   * the middle, and the grid runs to every edge. It used to be the floor's
   * extent from the origin (always 30 ft past the last wall, to the right
   * and below only) inside a 100vw x 100vh CSS margin with no grid, so a new
   * plan sat in a lopsided board with the grid off in the bottom right.
   * While a drag is going on the board holds still (see below); it is
   * fitted to the drawing again when the drag ends. */
  const BOARD_MIN_FT = 20, GRID_MIN_PX = 8;
  let heldBoard = null;
  function boardFt() {
    const floor = Store.floor(), c = contentFt();
    if (!floor || !c) return null;
    const pf = (Number(S.project && S.project.ppf) || 22) * (S.view.zoom || 1);
    const mx = Math.max(BOARD_MIN_FT, ((wrap && wrap.clientWidth) || 1200) / pf);
    const my = Math.max(BOARD_MIN_FT, ((wrap && wrap.clientHeight) || 800) / pf);
    let b = [c[0] - mx, c[1] - my, c[2] + mx, c[3] + my];
    if (busy() && heldBoard && heldBoard.floor === floor.id) {
      /* Held still for the whole drag unless the drawing runs off it: every
       * change of the board moves its origin and the scroll with it, and the
       * browser rounds each scroll to a whole pixel, so a board that grew
       * with every step of a drag left the pointer a few pixels (a snap
       * step, zoomed out) behind where it was. */
      const h = heldBoard.b;
      if (c[0] >= h[0] && c[1] >= h[1] && c[2] <= h[2] && c[3] <= h[3]) return h;
      b = [Math.min(b[0], h[0]), Math.min(b[1], h[1]), Math.max(b[2], h[2]), Math.max(b[3], h[3])];
    }
    heldBoard = { floor: floor.id, b };
    return b;
  }
  /* The grid thins out when zoomed far out (one line every 1, 5, 25 ... ft)
   * rather than drawing thousands of lines a pixel apart. */
  function gridOpts() {
    const base = S.view.gridSize < 1 ? 1 : S.view.gridSize;
    const pf = (Number(S.project && S.project.ppf) || 22) * (S.view.zoom || 1);
    let size = base;
    while (size * pf < GRID_MIN_PX && size < 1e6) size *= 5;
    return { show: S.view.showGrid, size, major: size === base ? 5 : size * 5 };
  }

  function sceneOpts() {
    return {
      annotations: true, annotationScale: 1 / S.view.zoom,
      grid: gridOpts(),
      board: boardFt(),
      states: Store.previewStates(S.view.live ? S.states : {}),
      boundaries: S.boundaries,
      flooring: S.flooring,
      when: S.when,
      /* Flat, like the dashboard card: on a desktop Edge over a D3D11 GPU the
       * plan's blend modes made the canvas tear and blank while it scrolled
       * and zoomed, and its masks made it crawl. The export builds its own
       * scene and keeps full compositing. */
      compositing: 'flat',
      /* The light as data for the light canvas, where there is one. */
      light: canvasLight() ? 'data' : 'svg',
      /* BDH: always neutral (no night, no time of day); see below. */
      lampStops: quality().stops,
      /* An hour other than now is being shown: sun.sun cannot say where the
       * sun is then, so the house's location answers (sun.js `scene`). */
      sunPreview: !!S.when,
      /* BDH device pins (bdh-editor.js), sized for the screen. */
      pinNodes: window.BDHEditor && BDHEditor.pinNodes
        ? (item, P) => BDHEditor.pinNodes(item, P, S.view.zoom, Store.floor()) : undefined,
      /* The trace photo under the drawing, editor only. */
      backdropNodes: window.BDHEditor && BDHEditor.backdropNodes
        ? (fl, P) => BDHEditor.backdropNodes(fl, P, S.view.zoom) : undefined,
      labelScale: window.BDHEditor ? Math.max(0.6, Math.min(3, 1.3 / (S.view.zoom || 1))) : undefined,
      pinRadius: window.BDHEditor && BDHEditor.pinRadius ? BDHEditor.pinRadius() / (S.view.zoom || 1) : undefined,
      noDaylight: !!window.BDHEditor,
      overlayNodes: window.BDHEditor && BDHEditor.overlayNodes
        ? (fl, P) => BDHEditor.overlayNodes(fl, P, S.view.zoom) : undefined,
      lightMode: 'neutral',
    };
  }

  /* What is on screen, layer by layer, so a repaint can change only what
   * changed. The SVG keeps one group per layer for the life of the canvas and
   * each is brought in line with the new scene by PlanScene.patchChildren —
   * the same matching the dashboard card uses — instead of every element in
   * the plan being thrown away and made again on every drag step. */
  let painted = null;
  let paintedFloor = null;

  function paint() {
    if (paintFrame) { cancelAnimationFrame(paintFrame); paintFrame = 0; }
    nextFrame = null;
    const floor = Store.floor();
    if (!floor) {
      svg.replaceChildren();
      if (lower) for (const s of Object.values(lower)) s.replaceChildren();
      if (light) for (const h of Object.values(light)) h.clear();
      painted = null; lightScene = null;
      return;
    }
    const theme = Store.theme();

    /* BDH: the frame grows left and up when something is moved past the
     * board's origin. Keep the drawing where it was on screen when it does. */
    const was = scene && scene.projector && painted ? { x: scene.projector.X(0), y: scene.projector.Y(0), floor: paintedFloor } : null;
    scene = PlanScene.build(S.project, floor, S.library, theme, sceneOpts());
    paintedFloor = floor.id;
    ensureStack();
    const sliced = PlanScene.slicePlan(scene.order, !!scene.light);
    const svgSlices = sliced.filter((x) => x.kind === 'svg');
    const above = svgSlices[svgSlices.length - 1].layers;
    /* The SVGs under #canvas, by key; with no canvas the plan is all one. */
    const below = Object.fromEntries(Object.keys(lower).map((k) => [k, ((svgSlices.length > 1 && sliced.find((x) => x.key === k)) || { layers: [] }).layers]));

    for (const s of [svg, ...Object.values(lower)]) s.setAttribute('viewBox', `0 0 ${scene.width} ${scene.height}`);
    svg.setAttribute('width', scene.width * S.view.zoom);
    svg.setAttribute('height', scene.height * S.view.zoom);
    if (was && was.floor === floor.id) {
      const dx = (scene.projector.X(0) - was.x) * S.view.zoom, dy = (scene.projector.Y(0) - was.y) * S.view.zoom;
      if (dx) wrap.scrollLeft += dx;
      if (dy) wrap.scrollTop += dy;
    }
    stack.style.background = theme.sheet || '#fff';

    /* Every rendered layer is inert; all hit-testing happens in #fps-hits
     * below, which is the one place that decides what a click means. */
    const order = scene.order.join(',') + '|' + sliced.length;
    if (!painted || painted.order !== order || painted.defs.g.parentNode !== svg) {
      const group = (id, attrs) => ({ g: el('g', Object.assign({ id }, attrs)), state: null });
      const layer = (key) => Object.assign(group('fps-' + key, { 'pointer-events': 'none' }), { key });
      painted = {
        order,
        defs: { g: el('defs'), state: null },
        layers: above.map(layer),
        lower: Object.fromEntries(Object.entries(below).map(([k, ls]) => [k, { defs: { g: el('defs'), state: null }, layers: ls.map(layer) }])),
        hits: group('fps-hits'),
        overlay: el('g', { id: 'fps-overlay', 'pointer-events': 'none' }),
      };
      svg.replaceChildren(painted.defs.g, ...painted.layers.map((l) => l.g), painted.hits.g, painted.overlay);
      for (const [k, p] of Object.entries(painted.lower)) lower[k].replaceChildren(p.defs.g, ...p.layers.map((l) => l.g));
      for (const h of Object.values(light)) h.reset();
    }
    const patch = (slot, nodes) => { slot.state = PlanScene.patchChildren(slot.g, nodes, slot.state, nodeToEl); };
    const hits = hitNodes(floor);
    const listOf = (layers) => layers.map((l) => scene.layers[l.key] || []);
    /* Each SVG carries only the definitions its own layers reach. */
    patch(painted.defs, sliced.length > 1 ? PlanScene.defsFor(scene.layers.defs, listOf(painted.layers).concat([hits])) : scene.layers.defs);
    for (const layer of painted.layers) patch(layer, scene.layers[layer.key] || []);
    for (const p of Object.values(painted.lower)) {
      patch(p.defs, PlanScene.defsFor(scene.layers.defs, listOf(p.layers)));
      for (const layer of p.layers) patch(layer, scene.layers[layer.key] || []);
    }
    patch(painted.hits, hits);
    lightScene = scene;
    paintLight();

    /* The overlay starts empty on every paint, as it always has: selection,
     * guides and the measure group are drawn into it fresh. */
    painted.overlay.replaceChildren();
    drawSelection();
    /* BDH: an outline being drawn survives a repaint (a scroll, a zoom). */
    if (polyPts) drawPolyGhost(polyCursor);
  }

  /* Invisible hit targets, as scene nodes so they are patched like the rest.
   * Each carries what it hits as a data attribute, exactly as before. */
  function hitNodes(floor) {
    const out = [];
    const P = scene.projector;

    /* Rooms first, so every marker and opening added below sits ON TOP of them.
     * SVG resolves a click to the topmost sibling, so this order is what makes
     * "tap the lamp, not the room it stands in" true — the same back-to-front
     * rule `PlanScene.hitTargets()` documents for the dashboard card.
     *
     * This is also the fix for rooms not being selectable AT ALL. The room hit
     * shape used to be attached in the layer loop above, guarded by
     * `key === 'floors'` — but the renderer's layer is called `flooring`, so
     * that branch never ran and no room ever got a `data-room` attribute. Every
     * layer is `pointer-events: none`, so clicking a room reached nothing and
     * the only way to select one was through code.
     *
     * The shape is the room's own outline, so an L-shape and a curved wall are
     * hit exactly where they are drawn rather than by their bounding box. The
     * transparent STROKE is what makes clicking the wall itself select the
     * room: a wall is not a separate object, it is this polygon's edge. */
    for (const room of floor.rooms || []) {
      const pts = PlanScene.roomPoints(room);
      if (!pts.length) continue;
      const d = pts.map((p, i) => `${i ? 'L' : 'M'} ${P.X(p[0])} ${P.Y(p[1])}`).join(' ') + ' Z';
      out.push({ tag: 'path', attrs: {
        d, fill: 'transparent', stroke: 'transparent', 'stroke-width': 12,
        class: 'hit room-hit', 'data-room': String(room.id),
      } });
    }

    /* Item targets come from `PlanScene.hitTargets()` — the SAME function the
     * dashboard card hit-tests with, so what is easy to grab here is what will
     * be easy to tap there.
     *
     * This used to be a third hand-written copy of that geometry, and it had
     * drifted into two bugs the review found. Every non-furniture marker got a
     * fixed `render.tap` circle, so a signage board six feet wide was clickable
     * only within 17px of its middle; and a perimeter cove got that same circle
     * at a point in the middle of the room, so the strip you can see was never
     * the thing you could click. The shared function knows how big a marker is
     * DRAWN and traces a cove's actual outline.
     *
     * It also sorts biggest-first, so the smallest thing under the pointer ends
     * up last and therefore on top: a small light standing on a big board is
     * reached before the board, rather than whichever happened to be placed
     * later winning. Rooms, openings and the name chips keep their own loops —
     * the editor selects a sub-rect on its own id where the card resolves it to
     * the primary room, and a draggable badge has to beat a marker here and
     * must not there. */
    /* Without dashboard tap areas: a solar marker's tap area is its whole
     * array, and here it hid the array — every click on it selected the small
     * marker, so turning "the array" only ever turned the marker's icon. */
    for (const t of PlanScene.hitTargets(floor, S.library, P, S.states, null, { tapAreas: false })) {
      if (t.target !== 'item') continue;
      /* BDH device pins: a 48 px circle on screen, whatever the zoom. */
      const it = window.BDHEditor && BDHEditor.pinNodes ? (floor.items || []).find((x) => String(x.id) === String(t.id)) : null;
      if (it && it.kind !== 'furniture') {
        out.push({ tag: 'circle', attrs: { cx: P.X(it.at[0]), cy: P.Y(it.at[1]), r: 24 / S.view.zoom, fill: 'transparent',
          class: 'hit item-hit', 'data-item': String(it.id) } });
        continue;
      }
      out.push({ tag: t.tag, attrs: Object.assign({ class: 'hit item-hit' + (t.outline ? ' hit-outline' : '') }, t.attrs,
        { 'data-item': String(t.id) }) });
    }
    /* Openings are objects too — a door with a sensor animates, so it has to be
     * selectable to be bound. Its hit target is the opening's own span. */
    for (const op of floor.openings || []) {
      const room = (floor.rooms || []).find((r) => r.id === op.room);
      if (!room) continue;
      const edge = PlanScene.openingEdgeOf(room, op);
      if (!edge) continue;
      const at = op.at || 0, w = op.w || 2.5;
      const a = PlanScene.pointOn(edge, at);
      const b = PlanScene.pointOn(edge, at + w);
      out.push({ tag: 'line', attrs: {
        x1: P.X(a[0]), y1: P.Y(a[1]), x2: P.X(b[0]), y2: P.Y(b[1]),
        stroke: 'transparent', 'stroke-width': 14, class: 'hit item-hit', 'data-opening': String(op.id),
      } });
    }
    /* BDH: a shade on its window is drawn as a button there (bdh-editor.js
     * openingShadeNodes); tapping it selects the window, whose panel shows
     * the shade, and dragging it moves the button off the window (#67).
     * The same 48 px circle as a device pin. */
    if (window.BDHEditor && BDHEditor.openingShadeSpots) {
      for (const { op, at } of BDHEditor.openingShadeSpots(floor)) {
        out.push({ tag: 'circle', attrs: { cx: P.X(at[0]), cy: P.Y(at[1]), r: 24 / S.view.zoom, fill: 'transparent',
          class: 'hit item-hit', 'data-opening': String(op.id), 'data-shade-button': '1' } });
      }
    }
    for (const chip of scene.chips || []) {
      out.push({ tag: 'rect', attrs: { x: chip.x, y: chip.y, width: chip.width, height: chip.height,
        transform: chip.rot, fill: 'transparent', class: 'hit room-label-hit', style: 'cursor:move',
        'data-room-label': String(chip.roomId) } });
    }
    for (const note of floor.annotations || []) {
      out.push({ tag: 'circle', attrs: { cx: P.X(note.at[0]), cy: P.Y(note.at[1]), r: (touching() ? 22 : 15) / S.view.zoom, fill: 'transparent', class: 'hit annotation-hit', tabindex: 0, role: 'button', 'aria-label': `Note ${(floor.annotations || []).indexOf(note) + 1}: ${note.text}`,
        'data-annotation': String(note.id) } });
    }
    return out;
  }

  function overlay() { return svg.querySelector('#fps-overlay'); }

  function selectedLabel() {
    return S.selection?.kind === 'room' && S.selection.part === 'label' ? Store.selected() : null;
  }

  function labelBox(room) { return scene?.chips.find(c => c.roomId === room.id); }

  // Use the renderer's placed box, including its automatic collision avoidance.
  // Starting at the room centroid instead makes the first drag jump.
  function labelCentre(room) {
    const b = labelBox(room), P = scene.projector;
    return b ? [P.invX(b.x + b.width / 2), P.invY(b.y + b.height / 2)] : (room.chip_at || PlanScene.roomCentroid(room));
  }

  function keepLabelOnFloor(room, at, scale) {
    const b = labelBox(room), extent = Store.floor().extent || { w: 40, h: 40 };
    const factor = scale / Math.max(.25, Math.min(4, Number(room.chip_scale) || 1));
    const angle = (room.chip_rotate || 0) * Math.PI / 180;
    const w = b ? b.width * factor / scene.projector.ppf : 0;
    const h = b ? b.height * factor / scene.projector.ppf : 0;
    const rx = (Math.abs(w * Math.cos(angle)) + Math.abs(h * Math.sin(angle))) / 2;
    const ry = (Math.abs(w * Math.sin(angle)) + Math.abs(h * Math.cos(angle))) / 2;
    const clamp = (value, half, limit) => half * 2 >= limit ? limit / 2 : Math.max(half, Math.min(limit - half, value));
    return [round4(clamp(at[0], rx, extent.w)), round4(clamp(at[1], ry, extent.h))];
  }

  function drawAlignGuides(ov, P) {
    if (!alignGuides || !scene) return;
    if (alignGuides.guideX !== null) {
      ov.appendChild(el('line', { x1: P.X(alignGuides.guideX), y1: 0, x2: P.X(alignGuides.guideX), y2: scene.height, class: 'align-guide' }));
    }
    if (alignGuides.guideY !== null) {
      ov.appendChild(el('line', { x1: 0, y1: P.Y(alignGuides.guideY), x2: scene.width, y2: P.Y(alignGuides.guideY), class: 'align-guide' }));
    }
  }

  /* The floating "12.0 ft x 8.5 ft" readout set by a room/item resize drag —
   * same lifecycle as `alignGuides` above (set in move(), cleared in end()),
   * drawn as a small pill so it reads over the plan at any theme. */
  function drawDimLabel(ov) {
    if (!dimLabel) return;
    const g = el('g', { class: 'dim-label' });
    const w = dimLabel.text.length * 6.2 + 12;
    g.appendChild(el('rect', { x: dimLabel.x - w / 2, y: dimLabel.y - 10, width: w, height: 18, rx: 4 }));
    const t = el('text', { x: dimLabel.x, y: dimLabel.y + 4, 'text-anchor': 'middle' });
    t.textContent = dimLabel.text;
    g.appendChild(t);
    ov.appendChild(g);
  }

  /* Hover distance guides live in their own subgroup so a mousemove can
   * refresh just this — via `updateMeasureHover()` below — without paint()'s
   * full scene rebuild, the same reasoning `ghost()` follows for the poly/
   * aperture tools. `drawSelection()` recreates it empty on every real
   * repaint; the hover handler is the only thing that ever fills it in. */
  function drawMeasureAnchor(ov) {
    ov.appendChild(el('g', { id: 'fps-measure' }));
  }

  /* Four small pill labels, one per side of whichever boundary is in play —
   * the selected room's own box, or the plan's own extent when nothing (or
   * something that isn't a room) is selected — each showing the cursor's
   * distance to that edge. This is a hover aid only: it never touches the
   * project, and it draws nothing while a drag is in progress (the resize/
   * vertex drags already show `dimLabel` instead). */
  function updateMeasureHover(raw) {
    const g = svg.querySelector('#fps-measure');
    if (!g) return;
    g.replaceChildren();
    const cfg = guidesCfg();
    if (!cfg.enabled || !scene) return;
    const P = scene.projector;
    const sel = Store.selected();
    let left, top, right, bottom;
    if (sel && S.selection && S.selection.kind === 'room') {
      const [bx, by, bw, bh] = PlanScene.roomBBox(sel);
      left = bx; top = by; right = bx + bw; bottom = by + bh;
    } else {
      const extent = Store.floor().extent || { w: 40, h: 40 };
      left = 0; top = 0; right = extent.w; bottom = extent.h;
    }
    if (raw.x < left || raw.x > right || raw.y < top || raw.y > bottom) return;
    const pill = (x, y, text) => {
      const w = text.length * 6.2 + 10;
      const node = el('g', { class: 'dim-label measure-hover' });
      node.appendChild(el('rect', { x: x - w / 2, y: y - 9, width: w, height: 16, rx: 3 }));
      const t = el('text', { x, y: y + 3.5, 'text-anchor': 'middle' });
      t.textContent = text;
      node.appendChild(t);
      g.appendChild(node);
    };
    pill(P.X(raw.x), P.Y(top) + 10, fmtDist(raw.y - top, cfg.units));
    pill(P.X(right) - 22, P.Y(raw.y), fmtDist(right - raw.x, cfg.units));
    pill(P.X(raw.x), P.Y(bottom) - 10, fmtDist(bottom - raw.y, cfg.units));
    pill(P.X(left) + 22, P.Y(raw.y), fmtDist(raw.x - left, cfg.units));
  }

  /* A plain outline per member, deliberately with none of the single-
   * selection's handles: resize/rotate/reshape are all "one thing at a
   * time" operations by nature (what would resizing three different device
   * types by the same drag even mean?), so a multi-selection only ever
   * offers move/duplicate/delete/nudge — every one of which already reads
   * `S.multi` directly and does not need a handle to grab. */
  function drawMultiOutline(ov, P) {
    const floor = Store.floor();
    for (const m of S.multi) {
      if (m.kind === 'room') {
        const room = (floor.rooms || []).find((r) => r.id === m.id);
        if (!room) continue;
        const pts = PlanScene.roomPoints(room);
        const d = pts.map((p, i) => `${i ? 'L' : 'M'} ${P.X(p[0])} ${P.Y(p[1])}`).join(' ') + ' Z';
        ov.appendChild(el('path', { d, class: 'sel-outline multi' }));
      } else {
        const item = (floor.items || []).find((i) => i.id === m.id);
        if (!item) continue;
        const t = PlanScene.resolveType(S.library, item) || {};
        if ((item.kind || t.kind) === 'furniture') {
          const w = (item.props && item.props.w) || 3, h = (item.props && item.props.h) || 3;
          ov.appendChild(el('rect', { x: P.X(item.at[0]) - 2, y: P.Y(item.at[1]) - 2, width: P.S(w) + 4, height: P.S(h) + 4, class: 'sel-outline multi' }));
        } else {
          ov.appendChild(el('circle', { cx: P.X(item.at[0]), cy: P.Y(item.at[1]), r: ((t.render && t.render.tap) || 17) + 3, class: 'sel-outline multi' }));
        }
      }
    }
  }

  function drawSelection() {
    const ov = overlay();
    if (!ov) return;
    ov.replaceChildren();
    if (!scene) return;
    const P = scene.projector;
    drawMeasureAnchor(ov);

    if (S.multi.length > 1) {
      drawMultiOutline(ov, P);
      drawAlignGuides(ov, P);
      drawLockGuide(ov, P);
      return;
    }

    const sel = Store.selected();
    if (!sel) return;

    if (S.selection.kind === 'annotation') {
      ov.appendChild(el('circle', { cx: P.X(sel.at[0]), cy: P.Y(sel.at[1]), r: 16 / S.view.zoom, fill: 'none', stroke: '#2774d4', 'stroke-width': 2, 'pointer-events': 'none' }));
      return;
    }

    if (selectedLabel()) {
      const b = labelBox(sel);
      if (!b) return;
      const g = el('g', { transform: b.rot, 'pointer-events': 'all' });
      g.appendChild(el('rect', { x: b.x, y: b.y, width: b.width, height: b.height, class: 'sel-outline', 'pointer-events': 'none' }));
      for (const [dx, dy] of [[-1,-1], [1,-1], [-1,1], [1,1]]) {
        const handle = el('circle', { cx: b.x + b.width * (dx + 1) / 2, cy: b.y + b.height * (dy + 1) / 2,
          r: 5.5, class: 'handle', style: 'cursor:nwse-resize' });
        handle.dataset.labelResize = sel.id;
        g.appendChild(handle);
      }
      ov.appendChild(g);
      return;
    }

    if (S.selection.kind === 'opening') {
      const floor = Store.floor();
      const room = (floor.rooms || []).find((r) => r.id === sel.room);
      /* BDH: the opening's own edge (by index), not the first with its letter. */
      const edge = room && PlanScene.openingEdgeOf(room, sel);
      if (edge) {
        const at = sel.at || 0, w = sel.w || 2.5;
        const a = PlanScene.pointOn(edge, at);
        const b = PlanScene.pointOn(edge, at + w);
        ov.appendChild(el('line', {
          x1: P.X(a[0]), y1: P.Y(a[1]), x2: P.X(b[0]), y2: P.Y(b[1]),
          stroke: 'var(--accent)', 'stroke-width': 8, opacity: 0.5, 'stroke-linecap': 'round',
        }));
      }
      return;
    }
    if (S.selection.kind === 'room') {
      const pts = PlanScene.roomPoints(sel);
      const d = pts.map((p, i) => `${i ? 'L' : 'M'} ${P.X(p[0])} ${P.Y(p[1])}`).join(' ') + ' Z';
      ov.appendChild(el('path', { d, class: 'sel-outline' }));
      // Vertex handles: a rect room exposes its four corners, a polygon every
      // point. Dragging either edits the room in place.
      /* BDH: squares like the trace photo's corners, 15 px on screen at any
       * zoom, grabbed by the usual 48 px target (they were 11 px circles
       * that shrank with the zoom). */
      const g = el('g', { 'pointer-events': 'all', class: 'vertex-handle' });
      const vs = 15 / (S.view.zoom || 1);
      pts.forEach((p, i) => {
        const x = P.X(p[0]), y = P.Y(p[1]);
        const hit = hitBox(g, x, y, 'cursor:nwse-resize');
        hit.dataset.vertex = i;
        g.appendChild(el('rect', { x: x - vs / 2, y: y - vs / 2, width: vs, height: vs, rx: vs / 5,
          class: 'handle vertex', 'pointer-events': 'none', 'data-vertex-mark': i }));
      });
      ov.appendChild(g);
    } else {
      const t = PlanScene.resolveType(S.library, sel) || {};
      if ((sel.kind || t.kind) === 'furniture') {
        const b = furnitureBox(sel, t);
        ov.appendChild(el('rect', { x: P.X(sel.at[0]) - 2, y: P.Y(sel.at[1]) - 2, width: P.S(b.w) + 4, height: P.S(b.h) + 4,
          transform: `rotate(${b.rot} ${P.X(b.cx)} ${P.Y(b.cy)})`, class: 'sel-outline' }));
      } else {
        ov.appendChild(el('circle', { cx: P.X(sel.at[0]), cy: P.Y(sel.at[1]), r: ((t.render && t.render.tap) || 17) + 3, class: 'sel-outline' }));
      }
      drawRotateHandle(ov, sel, t, P);
      drawResizeHandles(ov, sel, t, P);
    }
    drawAlignGuides(ov, P);
    drawLockGuide(ov, P);
    drawDimLabel(ov);
  }

  /* ---------- resize ----------
   *
   * Same argument as the rotation handle: "how big is that ceiling fan" is a
   * thing you judge against the room it is in, not a number you can type. The
   * handles sit ON the edge they move, at the four compass points of the drawn
   * marker, so the gesture is the shape changing under your fingers.
   *
   * What the drag actually changes is the type's business, not this file's:
   * `render.resize` names the property and its unit. A fan resizes its SWEEP in
   * feet and stays honest against the plan's scale; a smoke detector resizes
   * only how big it is drawn, because at true scale it would be a dot nobody
   * can hit. `PlanScene.markerRadius` is the single answer to "how big is this
   * right now", shared with the renderer — a handle that sits anywhere other
   * than the edge it drags is worse than no handle at all. */
  function resizeSpec(type) {
    if (type?.kind === 'furniture') return { box: true };
    /* BDH: every other item is a device pin, drawn at one fixed size by
     * BDHEditor.pinNodes, so a size handle on it would do nothing (#55). */
    if (window.BDHEditor) return null;
    const r = (type && type.render) || {};
    const rz = r.resize;
    if (!rz || !rz.prop) return null;
    /* A type may declare a SECOND axis. Carried alongside rather than replacing
     * the first, so everything that only ever wanted one number still reads
     * `rz.prop` and behaves exactly as it did. */
    const rz2 = r.resize2;
    return rz2 && rz2.prop ? Object.assign({}, rz, { prop2: rz2.prop, spec2: rz2 }) : rz;
  }

  function furnitureBox(item, type) {
    const p = Object.assign({}, type.defaults, item.props);
    const w = p.w ?? 3, h = p.h ?? 3;
    return { w, h, cx: item.at[0] + w / 2, cy: item.at[1] + h / 2, rot: p.rot || 0 };
  }

  function turned(x, y, deg) {
    const a = deg * Math.PI / 180;
    return [x * Math.cos(a) - y * Math.sin(a), x * Math.sin(a) + y * Math.cos(a)];
  }

  /* Resize in the object's own axes. The opposite corner/edge remains fixed
     even when the stored, unrotated top-left has to move to preserve it. */
  function resizedBox(b, dx, dy, x, y, proportional) {
    const [lx, ly] = turned(x - b.cx, y - b.cy, -b.rot);
    let w = dx ? Math.max(.25, dx * lx + b.w / 2) : b.w;
    let h = dy ? Math.max(.25, dy * ly + b.h / 2) : b.h;
    if (proportional && dx && dy) {
      const scale = Math.max(w / b.w, h / b.h);
      w = b.w * scale; h = b.h * scale;
    }
    const [mx, my] = turned(dx * (w - b.w) / 2, dy * (h - b.h) / 2, b.rot);
    return { at: [b.cx + mx - w / 2, b.cy + my - h / 2], w, h };
  }

  function frontAngle(item, type) {
    const p = Object.assign({}, type.defaults, item.props);
    return type.render?.front ?? Shapes.furnitureFront(type.render?.shape, p.variant);
  }

  function drawResizeHandles(ov, item, type, P) {
    const rz = resizeSpec(type);
    if (!rz) return;
    if (rz.box) {
      const b = furnitureBox(item, type);
      const g = el('g', { 'pointer-events': 'all', class: 'size-handle' });
      const size = HANDLE_PX() / (S.view.zoom || 1);
      /* BDH: edge handles only when the piece is big enough on screen that
       * they don't pile into the corners (a kitchen island at 50% on a tablet). */
      const roomy = (Math.min(b.w, b.h) * (S.view.zoom || 1)) >= HANDLE_PX() * 4;
      for (const [dx, dy] of [[-1,-1],[0,-1],[1,-1],[1,0],[1,1],[0,1],[-1,1],[-1,0]]) {
        if (!roomy && dx && dy === 0 || !roomy && dy && dx === 0) continue;
        const [x, y] = turned(dx * b.w / 2, dy * b.h / 2, b.rot);
        const angle = ((Math.atan2(dy, dx) * 180 / Math.PI + b.rot) % 180 + 180) % 180;
        const cursor = ['ew', 'nwse', 'ns', 'nesw'][Math.round(angle / 45) % 4];
        const handle = hitBox(g, P.X(b.cx + x), P.Y(b.cy + y), `cursor:${cursor}-resize`);
        g.appendChild(el('rect', { x: P.X(b.cx + x) - size / 2, y: P.Y(b.cy + y) - size / 2,
          width: size, height: size, rx: size / 2, class: 'handle', 'pointer-events': 'none' }));
        handle.dataset.resize = item.id;
        handle.dataset.dx = dx; handle.dataset.dy = dy;
        handle.appendChild(el('title', {}, 'Drag to resize; Shift keeps proportions'));
      }
      ov.appendChild(g);
      return;
    }
    const R = PlanScene.markerRadius(item, type, P);
    const cx = P.X(item.at[0]), cy = P.Y(item.at[1]);
    const g = el('g', { 'pointer-events': 'all', class: 'size-handle' });
    const rot = item.props?.rot ?? type.defaults?.rot ?? 0;
    /* A marker with TWO axes has a footprint, not a radius, so the outline that
     * shows what you are about to drag has to be the box — a circle round a
     * slim signage board says its depth is its width, which is the whole thing
     * being fixed here. */
    if (rz.prop2) {
      const e = PlanScene.markerExtent(item, type, P);
      g.appendChild(el('rect', {
        x: cx - e.rx, y: cy - e.ry, width: e.rx * 2, height: e.ry * 2,
        transform: rot ? `rotate(${rot} ${cx} ${cy})` : null,
        fill: 'none', stroke: 'var(--accent)', 'stroke-width': 1, opacity: 0.5, 'pointer-events': 'none',
      }));
    } else {
      g.appendChild(el('circle', { cx, cy, r: R, fill: 'none', stroke: 'var(--accent)', 'stroke-width': 1, opacity: 0.5, 'pointer-events': 'none' }));
    }
    /* Four, not one: whichever edge is nearest your finger is the one you
     * grab, and on a phone that matters more than it looks.
     *
     * With two axes each PAIR drives its own property, and the handles sit on
     * the object's own axes rather than the screen's — otherwise a board turned
     * ninety degrees would have its width dragged by the handle that visibly
     * moves its depth. */
    const line = type.render?.shape === 'line';
    const directions = line ? [[-1, 0], [1, 0]] : [[0, -1], [1, 0], [0, 1], [-1, 0]];
    const ext = rz.prop2 ? PlanScene.markerExtent(item, type, P) : null;
    for (const [dx, dy] of directions) {
      const rx = ext ? ext.rx : R, ry = ext ? ext.ry : R;
      const [ox, oy] = turned(dx * rx, dy * ry, (line || ext) ? rot : 0);
      const size = HANDLE_PX() / (S.view.zoom || 1);
      const h = hitBox(g, cx + ox, cy + oy, `cursor:${dx ? 'ew-resize' : 'ns-resize'}`);
      g.appendChild(el('rect', {
        x: cx + ox - size / 2, y: cy + oy - size / 2, width: size, height: size, rx: size / 4,
        class: 'handle', 'pointer-events': 'none',
      }));
      h.dataset.resize = item.id;
      /* Which of the two properties this handle drags. Read back on pointerdown
       * so the drag never has to guess from the direction it ended up moving. */
      if (ext) h.dataset.axis = dx ? 'x' : 'y';
    }
    ov.appendChild(g);
  }

  /* px radius -> the value the property is stored in, clamped to the type's
   * own declared range. The inverse of markerRadius, and it has to stay that
   * way: they are the two halves of one round trip. */
  function radiusToProp(R, rz, P) {
    // A ft-resized marker is drawn at HALF its footprint (a radius), so the
    // round trip back to the property has to double it again.
    const raw = rz.unit === 'ft' ? (R * 2) / (P.ppf || 22) : R;
    return clampProp(raw, rz);
  }

  /* The clamping half of `radiusToProp`, on its own — for a value already in
   * the property's own units, which is what scaling one axis by the other's
   * ratio produces. */
  function clampProp(v, spec) {
    const lo = typeof spec.min === 'number' ? spec.min : 0.5;
    const hi = typeof spec.max === 'number' ? spec.max : 200;
    return Math.max(lo, Math.min(hi, Math.round(v * 4) / 4));
  }

  /* A keyboard resize scales the WHOLE footprint. Growing only the first axis
   * would quietly change a slim board's proportions every time somebody pressed
   * the bigger button, which is the opposite of what that button promises. */
  function scaleSecondAxis(item, type, rz, mul, P) {
    if (!rz || !rz.prop2) return;
    const e = PlanScene.markerExtent(item, type, P);
    const now = rz.spec2.unit === 'ft' ? (e.ry * 2) / (P.ppf || 22) : e.ry;
    item.props[rz.prop2] = clampProp(now * mul, rz.spec2);
  }

  /* Keyboard resize, for the same reason rotation has one: a 7px square is not
   * a target on a touch screen. */
  function nudgeSize(mul) {
    const label = selectedLabel();
    if (label) {
      const scale = Math.max(.25, Math.min(4, (label.chip_scale || 1) * mul));
      const at = keepLabelOnFloor(label, labelCentre(label), scale);
      Store.mutate(() => { label.chip_scale = scale; label.chip_at = at; }, 'resize room label');
      return;
    }
    if (!scene) return;
    const P = scene.projector;
    if (S.multi.length > 1) {
      const floor = Store.floor();
      const targets = S.multi.filter((m) => m.kind === 'item').map((m) => floor.items.find((i) => i.id === m.id))
        .filter(Boolean).map((item) => ({ item, type: PlanScene.resolveType(S.library, item) || {} }))
        .map((x) => ({ ...x, rz: resizeSpec(x.type) })).filter((x) => x.rz);
      if (!targets.length) { toast('Nothing in the selection has a size to set.', true); return; }
      Store.mutate(() => {
        for (const { item, type, rz } of targets) {
          if (rz.box) {
            const b = furnitureBox(item, type);
            item.props = Object.assign({}, item.props, { w: Math.max(.25, b.w * mul), h: Math.max(.25, b.h * mul) });
            item.at = [b.cx - item.props.w / 2, b.cy - item.props.h / 2];
            continue;
          }
          const now = radiusToProp(PlanScene.markerRadius(item, PlanScene.resolveType(S.library, item) || {}, P), rz, P);
          item.props = item.props || {};
          scaleSecondAxis(item, type, rz, mul, P);
          item.props[rz.prop] = radiusToProp(rz.unit === 'ft' ? (now * mul * (P.ppf || 22)) / 2 : now * mul, rz, P);
        }
      }, 'resize selection');
      return;
    }
    if (!S.selection || S.selection.kind !== 'item') return;
    const item = Store.selected();
    if (!item) return;
    const type = PlanScene.resolveType(S.library, item) || {};
    const rz = resizeSpec(type);
    if (!rz) { toast(`${type.label || item.type} has no size to set.`, true); return; }
    if (rz.box) {
      const b = furnitureBox(item, type);
      Store.mutate(() => {
        item.props = Object.assign({}, item.props, { w: Math.max(.25, b.w * mul), h: Math.max(.25, b.h * mul) });
        item.at = [b.cx - item.props.w / 2, b.cy - item.props.h / 2];
      }, 'resize furniture');
      return;
    }
    const now = radiusToProp(PlanScene.markerRadius(item, type, P), rz, P);
    Store.mutate(() => {
      item.props = item.props || {};
      /* Second axis first: it reads the CURRENT extent, so scaling it after the
       * first axis had already moved would compound the two. */
      scaleSecondAxis(item, type, rz, mul, P);
      item.props[rz.prop] = radiusToProp(
        rz.unit === 'ft' ? (now * mul * (P.ppf || 22)) / 2 : now * mul, rz, P,
      );
    }, 'resize');
  }

  /* ---------- rotation ----------
   *
   * A number field is the wrong instrument for "point the camera at the gate":
   * you cannot read a bearing off a drawing, so you end up typing 45, looking,
   * typing 60, looking. The handle turns it into the gesture it always was.
   *
   * Angles are SCREEN degrees — 0 points up, positive turns clockwise — the
   * same frame `WALL_NORMAL` and the sun's `screenUpBearing` use. Compass
   * bearings live in exactly one place and this is not it. */
  function rotatable(type) {
    /* BDH: a device pin is drawn upright whatever its `rot`, and no turn is
     * saved for it, so only furniture turns (#55). */
    if (window.BDHEditor && type && type.kind !== 'furniture') return false;
    return !!(type && (type.props || []).some((p) => p.key === 'rot'));
  }

  /* Furniture is placed by its top-left corner and turns about its middle;
   * a marker is a point and turns about itself. */
  function rotationCentre(item, type, P) {
    const kind = item.kind || type.kind;
    if (kind === 'furniture') {
      const d = type.defaults || {}, p = item.props || {};
      const w = p.w ?? d.w ?? 3, h = p.h ?? d.h ?? 3;
      return [P.X(item.at[0]) + P.S(w) / 2, P.Y(item.at[1]) + P.S(h) / 2, Math.max(P.S(w), P.S(h)) / 2 + 18];
    }
    return [P.X(item.at[0]), P.Y(item.at[1]), Math.max((type.render && type.render.tap) || 17, PlanScene.markerRadius(item, type, P)) + 16];
  }

  /* Where the knob sits: along the facing, `radius` out — pulled back along the
   * same line when that would leave the drawing. The SVG clips at its own edge,
   * so an array against the top of the floor had its knob drawn where nobody
   * could reach it. The drag reads only the angle, so a shorter arm turns it
   * exactly the same. `minR` keeps it off the centre it turns about. */
  function knobAt(cx, cy, radius, deg, width, height, margin, minR) {
    const a = deg * Math.PI / 180, dx = Math.sin(a), dy = -Math.cos(a);
    const room = (c, d, size) => (d > 1e-9 ? (size - margin - c) / d : d < -1e-9 ? (margin - c) / d : Infinity);
    const r = Math.max(minR, Math.min(radius, room(cx, dx, width), room(cy, dy, height)));
    return [cx + dx * r, cy + dy * r];
  }

  function drawRotateHandle(ov, item, type, P) {
    if (!rotatable(type)) return;
    const [cx, cy, radius] = rotationCentre(item, type, P);
    const deg = (Number((item.props && item.props.rot) ?? (type.defaults || {}).rot ?? 0) || 0) + frontAngle(item, type);
    const knobR = KNOB_PX() / (S.view.zoom || 1);
    const [hx, hy] = knobAt(cx, cy, radius, deg,
      scene ? scene.width : Infinity, scene ? scene.height : Infinity, knobR + 4 / (S.view.zoom || 1), knobR * 3);

    const g = el('g', { 'pointer-events': 'all', class: 'rot-handle' });
    g.appendChild(el('circle', { cx, cy, r: radius, fill: 'none', stroke: 'var(--accent)', 'stroke-width': 1, 'stroke-dasharray': '2 4', opacity: 0.45, 'pointer-events': 'none' }));
    g.appendChild(el('line', { x1: cx, y1: cy, x2: hx, y2: hy, stroke: 'var(--accent)', 'stroke-width': 1.2, opacity: 0.6, 'pointer-events': 'none' }));
    /* Constant on SCREEN, like the square resize handles beside it: a radius in
     * scene units alone drew a 6px knob at Fit and a 36px one at 600%. */
    const knob = hitBox(g, hx, hy, 'cursor:grab');
    knob.dataset.rotate = item.id;
    g.appendChild(el('circle', { cx: hx, cy: hy, r: KNOB_PX() / (S.view.zoom || 1), class: 'handle', 'pointer-events': 'none' }));
    ov.appendChild(g);
  }

  const norm360 = (d) => ((Math.round(d) % 360) + 360) % 360;


  /* Keyboard rotation, so a marker can be turned without hunting for a 6px
   * knob on a phone. Same undo granularity as the drag: one step, one entry. */
  function nudgeRotation(delta) {
    const label = selectedLabel();
    if (label) {
      Store.mutate(() => { label.chip_rotate = norm360((label.chip_rotate || 0) + delta); }, 'rotate room label');
      return;
    }
    if (S.multi.length > 1) {
      const floor = Store.floor();
      const targets = S.multi.filter((m) => m.kind === 'item').map((m) => floor.items.find((i) => i.id === m.id))
        .filter((item) => item && rotatable(PlanScene.resolveType(S.library, item) || {}));
      if (!targets.length) { toast('Nothing in the selection has a facing to set.', true); return; }
      Store.mutate(() => {
        for (const item of targets) {
          item.props = item.props || {};
          item.props.rot = norm360((Number(item.props.rot) || 0) + delta);
        }
      }, 'rotate selection');
      return;
    }
    if (!S.selection || S.selection.kind !== 'item') return;
    const item = Store.selected();
    if (!item) return;
    const type = PlanScene.resolveType(S.library, item) || {};
    if (!rotatable(type)) { toast(`${type.label || item.type} has no facing to set.`, true); return; }
    Store.mutate(() => {
      item.props = item.props || {};
      item.props.rot = norm360((Number(item.props.rot) || 0) + delta);
    }, 'rotate');
  }

  /* Keyboard nudge for POSITION, the plain-arrow-keys counterpart to `[`/`]`
   * for rotation and `-`/`+` for size — same reasoning: a 7px handle is hard
   * to grab exactly, on a touch screen there is no hover to find it with, and
   * "move it 3 inches to the left" is a keyboard sentence, not a mouse one.
   * Works for a room too, unlike rotation/resize, because dragging a whole
   * room a few inches is just as fiddly as dragging one marker. */
  function nudgePosition(dx, dy) {
    if (S.selection?.kind === 'annotation') {
      const note = Store.selected();
      if (note) Store.mutate(() => { note.at = [note.at[0] + dx, note.at[1] + dy]; }, 'move note');
      return;
    }
    const label = selectedLabel();
    if (label) {
      const at = labelCentre(label);
      const next = keepLabelOnFloor(label, [at[0] + dx, at[1] + dy], label.chip_scale || 1);
      Store.mutate(() => { label.chip_at = next; }, 'move room label');
      return;
    }
    const floor = Store.floor();
    if (S.multi.length > 1) {
      const roomIds = new Set(S.multi.filter((m) => m.kind !== 'item').map((m) => m.id));
      const riders = openingsOf(floor, roomIds, new Set(S.multi.filter((m) => m.kind === 'item').map((m) => m.id)));
      Store.mutate(() => {
        for (const m of S.multi) {
          if (m.kind === 'item') {
            const item = floor.items.find((i) => i.id === m.id);
            if (item) item.at = [round4(item.at[0] + dx), round4(item.at[1] + dy)];
          } else {
            const room = floor.rooms.find((r) => r.id === m.id);
            if (!room) continue;
            if (room.shape === 'poly' && room.points) room.points = room.points.map((p) => [round4(p[0] + dx), round4(p[1] + dy)]);
            else if (room.rect) room.rect = [round4(room.rect[0] + dx), round4(room.rect[1] + dy), room.rect[2], room.rect[3]];
          }
        }
        carryOpenings(riders, dx, dy);
      }, 'move selection');
      return;
    }
    if (!S.selection) return;
    if (S.selection.kind === 'item') {
      const item = Store.selected();
      if (!item) return;
      Store.mutate(() => { item.at = [round4(item.at[0] + dx), round4(item.at[1] + dy)]; }, 'move');
    } else if (S.selection.kind === 'room') {
      const room = Store.selected();
      if (!room) return;
      Store.mutate(() => {
        carryOpenings(openingsOf(floor, new Set([room.id])), dx, dy);
        if (room.shape === 'poly' && room.points) room.points = room.points.map((p) => [round4(p[0] + dx), round4(p[1] + dy)]);
        else if (room.rect) room.rect = [round4(room.rect[0] + dx), round4(room.rect[1] + dy), room.rect[2], room.rect[3]];
      }, 'move room');
    }
  }

  /* Ctrl/Cmd+D, the shortcut every one of these tools uses for "one more of
   * this, right here" — offset slightly so the copy is visibly a copy and
   * not just a click that did nothing, then selected so it can be dragged
   * into place immediately, the same "ready without another click" promise
   * placeType()/onSelectedHandleOrBody() already make for a fresh placement. */
  function duplicateSelected() {
    if (selectedLabel()) { toast('Each room has one name badge.'); return; }
    const OFFSET = 1;
    if (S.multi.length > 1) {
      const floor = Store.floor();
      const copies = [];
      Store.mutate(() => {
        for (const m of S.multi) {
          if (m.kind === 'item') {
            const item = floor.items.find((i) => i.id === m.id);
            if (!item) continue;
            const copy = Store.clone(item);
            copy.id = Store.newItemId(copy.kind);
            copy.at = [round4(item.at[0] + OFFSET), round4(item.at[1] + OFFSET)];
            floor.items.push(copy);
            copies.push({ kind: 'item', id: copy.id });
          } else {
            const room = floor.rooms.find((r) => r.id === m.id);
            if (!room) continue;
            const copy = Store.clone(room);
            copy.id = Store.newRoomId((room.name || 'Room') + ' copy');
            copy._autoId = true;
            if (copy.shape === 'poly' && copy.points) copy.points = copy.points.map((p) => [round4(p[0] + OFFSET), round4(p[1] + OFFSET)]);
            else if (copy.rect) copy.rect = [round4(copy.rect[0] + OFFSET), round4(copy.rect[1] + OFFSET), copy.rect[2], copy.rect[3]];
            floor.rooms.push(copy);
            copies.push({ kind: 'room', id: copy.id });
          }
        }
      }, 'duplicate selection');
      Store.setMulti(copies);
      return;
    }
    if (!S.selection) return;
    const floor = Store.floor();
    if (S.selection.kind === 'item') {
      const item = Store.selected();
      if (!item) return;
      const copy = Store.clone(item);
      copy.id = Store.newItemId(copy.kind);
      copy.at = [round4(item.at[0] + OFFSET), round4(item.at[1] + OFFSET)];
      Store.mutate(() => { floor.items.push(copy); }, 'duplicate');
      Store.select('item', copy.id);
    } else if (S.selection.kind === 'room') {
      const room = Store.selected();
      if (!room) return;
      const copy = Store.clone(room);
      copy.id = Store.newRoomId((room.name || 'Room') + ' copy');
      copy._autoId = true;
      if (copy.shape === 'poly' && copy.points) copy.points = copy.points.map((p) => [round4(p[0] + OFFSET), round4(p[1] + OFFSET)]);
      else if (copy.rect) copy.rect = [round4(copy.rect[0] + OFFSET), round4(copy.rect[1] + OFFSET), copy.rect[2], copy.rect[3]];
      Store.mutate(() => { floor.rooms.push(copy); }, 'duplicate');
      Store.select('room', copy.id);
    } else {
      toast('Nothing to duplicate — openings follow their wall, not a copy.', true);
    }
  }
  function ghost(node) {
    const ov = overlay();
    if (!ov) return;
    ov.replaceChildren();
    if (node) ov.appendChild(node);
  }

  /* ---------- nearest wall edge (for the opening tool) ---------- */

  function roomEdges(room) {
    /* BDH: the scene's own edges (index, letter from the inward side,
     * diagonal flag), so an opening is placed on the edge that was hit and
     * named the way the inspector names it (issues #27, #30). */
    return PlanScene.roomEdges ? PlanScene.roomEdges(room) : [];
  }

  function nearestEdge(ft, maxFt) {
    const floor = Store.floor();
    let best = null;
    for (const room of floor.rooms || []) {
      for (const e of roomEdges(room)) {
        const vx = e.b[0] - e.a[0], vy = e.b[1] - e.a[1];
        const L = vx * vx + vy * vy;
        let t = L ? ((ft.x - e.a[0]) * vx + (ft.y - e.a[1]) * vy) / L : 0;
        t = Math.max(0, Math.min(1, t));
        const px = e.a[0] + t * vx, py = e.a[1] + t * vy;
        const d = Math.hypot(ft.x - px, ft.y - py);
        if (d < (maxFt || 1.2) && (!best || d < best.d)) best = { room, edge: e, d, at: [px, py], t };
      }
    }
    return best;
  }

  /* ---------- interaction ---------- */

  let drag = null;
  let polyPts = null;
  /* Set by an in-progress item/group drag, read by drawSelection() so the
   * guide lines live in the same overlay group the selection outline does —
   * paint() rebuilds that group from scratch every call, so there is nowhere
   * else for a mid-drag guide to persist between one move() and the next. */
  let alignGuides = null;

  /* Set the same way `alignGuides` is (drawn from `drawSelection()`, cleared
   * in `end()`): a floating "12.0 ft x 8.5 ft" readout that follows a room
   * or item resize, in scene pixels so it sits at the cursor regardless of
   * zoom. */
  let dimLabel = null;

  /* ---------- the axis lock ----------
   *
   * Extending a room upward means dragging a corner straight up, and neither a
   * mouse nor a finger goes straight: the sideways slip lands as a real change
   * to the other dimension, silently, because your hand is on top of the
   * evidence. Every drawing tool answers this with a modifier, and a modifier
   * is exactly what a tablet does not have.
   *
   * So the lock LATCHES on its own. Once a drag has travelled far enough to
   * have a direction, whichever axis dominates wins and the other is pinned —
   * until you deliberately move off it by the same distance again, which
   * releases it. A 45-degree drag latches to the diagonal instead, so
   * "bigger, keeping the shape" is a gesture rather than a held key.
   *
   * Shift forces the latch immediately, for a mouse that already knows. Alt
   * suppresses it entirely, which is what Alt already means here — "ignore the
   * help".
   *
   * The hysteresis is what makes it usable rather than infuriating: latching on
   * the first pixel of travel would fight anyone genuinely dragging diagonally,
   * and never latching is the bug being fixed. */
  const LOCK_PX = () => (touching() ? 30 : 22);

  /* Where to draw the "you are locked to this line" guide, in FEET, set by
   * `applyLock` and read by `drawSelection()` — the same arrangement
   * `alignGuides` uses, and for the same reason: paint() rebuilds the overlay
   * every call, so a mid-drag hint has nowhere else to live. */
  let lockGuide = null;

  function applyLock(d, dx, dy, ev, anchor, move) {
    if (ev && ev.altKey) { d.lock = null; lockGuide = null; return { dx, dy, axis: null }; }
    /* BDH: a MOVE follows the pointer on both axes. The latch below was made
     * for stretching a corner; on a move it latched onto whichever direction
     * the first few pixels went, and a drag that began on a slant stayed on
     * the 45-degree line for good (the diagonal latch had no way out), so a
     * room could only be moved diagonally. A move is constrained only while
     * Shift is held, to whichever axis it has travelled further on. */
    if (move) {
      const lock = ev && ev.shiftKey ? (Math.abs(dx) >= Math.abs(dy) ? 'x' : 'y') : null;
      d.lock = lock;
      lockGuide = lock && anchor ? { axis: lock, at: anchor, dx, dy } : null;
      if (lock === 'x') return { dx, dy: 0, axis: 'x' };
      if (lock === 'y') return { dx: 0, dy, axis: 'y' };
      return { dx, dy, axis: null };
    }
    /* `dx`/`dy` arrive in FEET — every drag in this file works in plan
     * coordinates — while the threshold is a distance on SCREEN, because what
     * counts as "a deliberate sideways move" is a property of the hand, not of
     * the house. Screen pixels per foot is `ppf * zoom`, so the gate converts
     * once here and the rest of the function stays in feet. */
    const perFt = ((scene && scene.projector && scene.projector.ppf) || 22) * (S.view.zoom || 1);
    const gate = LOCK_PX() / (perFt || 22);
    const ax = Math.abs(dx), ay = Math.abs(dy);
    const far = Math.max(ax, ay) >= gate;
    if (far || (ev && ev.shiftKey)) {
      const diagonal = Math.min(ax, ay) > 0 && Math.abs(ax - ay) <= Math.max(ax, ay) * 0.2;
      const wants = diagonal ? 'd' : ax > ay * 2.5 ? 'x' : ay > ax * 2.5 ? 'y' : null;
      /* Latch onto a clear direction, and let go only for a deliberate move off
       * it — twice the threshold on the pinned axis.
       *
       * Measured against the THRESHOLD, not against how far the drag has
       * travelled along the axis it is locked to. Comparing the two makes the
       * lock stickier the longer you drag: stretch a room a hundred pixels
       * upward and you would need a hundred pixels sideways to get out of it,
       * which reads as the editor having jammed. */
      const release = gate * 2;
      if (!d.lock && wants) d.lock = wants;
      else if (d.lock === 'x' && ay >= release) d.lock = ay > ax * 2.5 ? 'y' : null;
      else if (d.lock === 'y' && ax >= release) d.lock = ax > ay * 2.5 ? 'x' : null;
      /* BDH: and off the diagonal the same way (it used to hold for good). */
      else if (d.lock === 'd' && Math.abs(ax - ay) >= release) d.lock = ax > ay * 2.5 ? 'x' : ay > ax * 2.5 ? 'y' : null;
    }
    lockGuide = d.lock && anchor ? { axis: d.lock, at: anchor, dx, dy } : null;
    if (d.lock === 'x') return { dx, dy: 0, axis: 'x' };
    if (d.lock === 'y') return { dx: 0, dy, axis: 'y' };
    if (d.lock === 'd') {
      /* Equal travel on both axes, signs kept — the diagonal you are actually
       * on, not always the down-right one. */
      const m = (ax + ay) / 2;
      return { dx: Math.sign(dx) * m, dy: Math.sign(dy) * m, axis: 'd' };
    }
    return { dx, dy, axis: null };
  }

  /* A hairline through where the drag started, along the axis it is pinned to.
   * Drawn in the accent colour and dashed so it reads as guidance rather than
   * as something on the plan. */
  function drawLockGuide(ov, P) {
    if (!lockGuide) return;
    const x = P.X(lockGuide.at[0]), y = P.Y(lockGuide.at[1]);
    const far = 4000;
    const seg = lockGuide.axis === 'x' ? [x - far, y, x + far, y]
      : lockGuide.axis === 'y' ? [x, y - far, x, y + far]
        : [x - far * Math.sign(lockGuide.dx || 1), y - far * Math.sign(lockGuide.dy || 1),
          x + far * Math.sign(lockGuide.dx || 1), y + far * Math.sign(lockGuide.dy || 1)];
    ov.appendChild(el('line', {
      x1: seg[0], y1: seg[1], x2: seg[2], y2: seg[3],
      stroke: 'var(--accent)', 'stroke-width': 1, 'stroke-dasharray': '6 5',
      opacity: 0.55, 'pointer-events': 'none',
    }));
  }

  /* Distance/dimension guides are a saved, project-level preference (the
   * user's "dashboard-level" setting) rather than session state like
   * `S.view.showGrid` — they should look the same to everyone who opens this
   * project, not reset per browser tab. Feet stay the one stored unit
   * everywhere (see concept-units.md); `units` only changes how this
   * editing aid FORMATS a number, never what is saved. */
  function guidesCfg() {
    return Object.assign({ enabled: true, units: 'ft' }, (S.project && S.project.guides) || {});
  }
  function fmtDist(ft, units) {
    const v = units === 'm' ? ft * 0.3048 : ft;
    return `${v.toFixed(v < 10 ? 2 : 1)}${units === 'm' ? ' m' : ' ft'}`;
  }

  /* Every other room and item on the floor, as a set of x/y coordinates
   * (feet) something can align TO: an item is just its own point; a room
   * contributes both edges and its centre. Deliberately not the room the
   * dragged item happens to sit in specifically — "line up with the wall of
   * the room next door" is exactly as common a thing to want as the current
   * room's own wall. */
  function alignCandidates(excludeItemIds, excludeRoomIds) {
    const floor = Store.floor();
    const xs = [], ys = [];
    for (const item of floor.items || []) {
      if (excludeItemIds.has(item.id)) continue;
      xs.push(item.at[0]); ys.push(item.at[1]);
    }
    for (const room of floor.rooms || []) {
      if (excludeRoomIds.has(room.id)) continue;
      const [bx, by, bw, bh] = PlanScene.roomBBox(room);
      xs.push(bx, bx + bw / 2, bx + bw);
      ys.push(by, by + bh / 2, by + bh);
    }
    return { xs, ys };
  }

  /* Snaps (nx, ny) — the CENTRE of whatever is being dragged — onto the
   * nearest candidate within a few screen pixels, independently per axis, and
   * says which value it snapped to so the caller can draw a guide there. A
   * pixel threshold rather than a feet one because "close enough to line up"
   * is a property of how it LOOKS, which changes with zoom; a fixed feet
   * tolerance would feel loose zoomed in and pick the wrong candidate zoomed
   * out. */
  const ALIGN_PX = 6;
  function snapAlign(nx, ny, cand, P) {
    let bestX = null, bestY = null;
    for (const cx of cand.xs) {
      const d = Math.abs(P.S(cx - nx));
      if (d <= ALIGN_PX && (!bestX || d < bestX.d)) bestX = { d, v: cx };
    }
    for (const cy of cand.ys) {
      const d = Math.abs(P.S(cy - ny));
      if (d <= ALIGN_PX && (!bestY || d < bestY.d)) bestY = { d, v: cy };
    }
    return {
      x: bestX ? bestX.v : nx, y: bestY ? bestY.v : ny,
      guideX: bestX ? bestX.v : null, guideY: bestY ? bestY.v : null,
    };
  }

  /* Snaps a dragged room CORNER onto another room's corner, or failing that
   * onto another room's wall, within the same few pixels as `snapAlign`.
   *
   * Two rooms meet in one wall only if their edges actually meet, and a hand
   * dropping a corner lands a hair off often enough that the plan grew a
   * second wall beside the first with a sliver of floor between them. A
   * corner on a corner is nearly always what was meant, so corners win over
   * walls at any distance inside the threshold. Answers null when nothing is
   * close, otherwise the point and a guide through it. */
  function snapVertex(x, y, rooms, skipRoomId, P) {
    let corner = null, wall = null;
    for (const room of rooms || []) {
      if (room.id === skipRoomId) continue;
      const pts = PlanScene.roomPoints(room);
      for (let i = 0; i < pts.length; i++) {
        const a = pts[i], b = pts[(i + 1) % pts.length];
        const dc = P.S(Math.hypot(a[0] - x, a[1] - y));
        if (dc <= ALIGN_PX && (!corner || dc < corner.d)) corner = { d: dc, x: a[0], y: a[1] };
        const ex = b[0] - a[0], ey = b[1] - a[1], ll = ex * ex + ey * ey;
        if (!ll) continue;
        const t = Math.max(0, Math.min(1, ((x - a[0]) * ex + (y - a[1]) * ey) / ll));
        const px = a[0] + ex * t, py = a[1] + ey * t;
        const dw = P.S(Math.hypot(px - x, py - y));
        if (dw <= ALIGN_PX && (!wall || dw < wall.d)) {
          wall = { d: dw, x: px, y: py, vertical: Math.abs(ex) < 1e-9, horizontal: Math.abs(ey) < 1e-9 };
        }
      }
    }
    if (corner) return { x: corner.x, y: corner.y, kind: 'corner', guideX: corner.x, guideY: corner.y };
    if (wall) {
      return { x: wall.x, y: wall.y, kind: 'wall',
        guideX: wall.vertical ? wall.x : null, guideY: wall.horizontal ? wall.y : null };
    }
    return null;
  }

  /* Nothing of the plan's own is under this point — sheet, grid, the margin
   * outside the floor. Everything the hit layer draws carries a data attribute
   * naming what it is, so "none of them" is the whole test. */
  function isBareFloor(target) {
    const d = (target && target.dataset) || {};
    return !(d.item || d.room || d.opening || d.roomLabel || d.labelResize
      || d.rotate || d.resize || d.vertex !== undefined);
  }

  function onSelectedHandleOrBody(target) {
    const sel = S.selection;
    if (!sel || !target.dataset) return false;
    const d = target.dataset;
    if (sel.kind === 'room') return d.vertex !== undefined || d.room === sel.id || d.roomLabel === sel.id || d.labelResize === sel.id;
    /* BDH: a selected window's shade button is grabbed like a pin's body. */
    if (sel.kind === 'opening') return !!d.shadeButton && d.opening === String(sel.id);
    return d.rotate === sel.id || d.resize === sel.id || d.item === sel.id;
  }

  /* The gesture layer sits in front of the tool logic: it decides whether this
   * press is one of the things a DEVICE does — pinch, two-finger pan, drag the
   * paper — before anything asks which tool is active. Below it, `beginInner`
   * is the original mouse logic, unchanged in what it means. */
  let holdTimer = null, contextHeld = false;
  function cancelHold() { clearTimeout(holdTimer); holdTimer = null; }
  function contextAt(ev) {
    const ft = feetAt(ev, false), candidates = [], seen = new Set();
    for (const node of document.elementsFromPoint(ev.clientX, ev.clientY)) {
      if (!svg.contains(node)) continue;
      const d = node.dataset || {};
      const kind = d.annotation ? 'annotation' : d.item ? 'item' : d.opening ? 'opening' : d.room || d.roomLabel ? 'room' : null;
      const id = d.annotation || d.item || d.opening || d.room || d.roomLabel;
      if (kind && !seen.has(kind + id)) { candidates.push({ kind, id }); seen.add(kind + id); }
    }
    /* The wall under the pointer is not one of the DOM's shapes — it is a
     * room's edge — so it is looked up geometrically and slotted in ahead of
     * the room it belongs to. Annotations owns that lookup because a headless
     * caller needs the same answer, and two implementations of "which wall is
     * this" drift the first time a curve or an override changes. */
    const nearest = Annotations.nearestEdge(Store.floor(), [ft.x, ft.y], 12 / (S.view.zoom * scene.projector.S(1)));
    if (nearest) candidates.splice(candidates.findIndex(c => c.kind === 'room') < 0 ? candidates.length : candidates.findIndex(c => c.kind === 'room'), 0, nearest);
    // Bare canvas is still somewhere: the floor, so feedback there has a scope.
    candidates.push({ kind: 'floor' });
    NotesUI.menu({ candidates, at: [ft.x, ft.y], x: ev.clientX, y: ev.clientY });
  }
  function locate(at) {
    if (!scene) return;
    const r = svg.getBoundingClientRect(), w = wrap.getBoundingClientRect();
    wrap.scrollLeft += r.left + scene.projector.X(at[0])*S.view.zoom - w.left - w.width/2;
    wrap.scrollTop += r.top + scene.projector.Y(at[1])*S.view.zoom - w.top - w.height/2;
  }
  function begin(ev) {
    if (ev.button === 2) return;
    cancelHold(); contextHeld = false;
    /* `isPrimary` means "the first pointer of its kind currently down", so a
     * primary press while the map still holds something is proof that the
     * something is stale — a pointerup delivered somewhere this element never
     * saw, which is what happens when a repaint detaches the node mid-drag and
     * pointer capture was refused. Left uncleared, the next press counts as a
     * second finger and the canvas answers a tap with a pinch. */
    if (ev.isPrimary && pointers.size) { pointers.clear(); settle(); }
    if (!drag) dragFloor = Store.floor();
    pointers.set(ev.pointerId, { x: ev.clientX, y: ev.clientY, type: ev.pointerType });
    setPointerKind(ev.pointerType);

    if (pointers.size === 2) { startPinch(); return; }
    if (pointers.size > 2) return;

    /* `timeStamp` is when the press HAPPENED, not when this handler got to
     * run. Selecting something rebuilds the inspector, and on a full house
     * that is most of a second of main thread — measured with a clock read
     * here, a real double tap 150 ms apart looked like two taps a second
     * apart, and never opened anything. */
    press = { x: ev.clientX, y: ev.clientY, t: ev.timeStamp || Date.now(), target: ev.target };
    if (S.tool === 'select' && ['touch', 'pen'].includes(ev.pointerType)) {
      holdTimer = setTimeout(() => {
        holdTimer = null;
        if (pointers.size !== 1 || drag?.moved) return;
        settle(); contextHeld = true;
        contextAt(ev);
      }, 500);
    }
    if (S.tool === 'select' && ev.target.dataset.annotation) {
      const id = ev.target.dataset.annotation;
      Store.select('annotation', id);
      drag = { mode: 'annotation', id, start: feetAt(ev, false), before: Store.selected().at.slice() };
      try { svg.setPointerCapture(ev.pointerId); } catch {}
      return;
    }
    beginInner(ev);
  }

  function startPan(ev, tap) {
    drag = { mode: 'pan', sx: ev.clientX, sy: ev.clientY, sl: wrap.scrollLeft, st: wrap.scrollTop, tap };
    svg.classList.add('panning');
    /* A pointer that has already gone (a stylus that cancelled, a finger the
     * OS took for a system gesture) makes this throw, and an exception here
     * would abandon the drag half-built. Capture is an optimisation; the pan
     * works without it as long as the pointer stays over the canvas. */
    try { svg.setPointerCapture(ev.pointerId); } catch (e) { /* uncaptured, still tracked */ }
  }

  /* A second finger arrives. Whatever the first one had begun is finished
   * where it stands — committed if it had actually moved something, dropped if
   * it had not — because carrying a half-finished room drag through a pinch is
   * how a plan ends up with a wall somewhere nobody put it. */
  function startPinch() {
    if (drag) {
      if (drag.mode !== 'pan' && drag.moved) end({ pointerId: -1, clientX: press.x, clientY: press.y });
      else { drag = null; ghost(null); }
    }
    const [a, b] = [...pointers.values()];
    gesture = {
      dist: Math.hypot(a.x - b.x, a.y - b.y) || 1,
      mid: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 },
      zoom: S.view.zoom,
    };
    for (const id of pointers.keys()) { try { svg.setPointerCapture(id); } catch (e) { /* already gone */ } }
    svg.classList.add('panning');
  }

  /* What a tap did, once it is known to have been a tap. On a touch screen a
   * drag on empty floor pans instead of selecting, so the selection this press
   * MIGHT have meant is decided at pointer-up rather than pointer-down — which
   * is also why it takes the target recorded then, not whatever is under the
   * finger after the plan has slid past it. */
  function tapSelect(target) {
    const d = (target && target.dataset) || {};
    if (d.roomLabel || d.labelResize) { Store.select('room', d.roomLabel || d.labelResize, 'label'); return; }
    if (d.opening) { Store.select('opening', d.opening); return; }
    if (d.item || d.room) {
      const kind = d.item ? 'item' : 'room';
      if (S.view.multiSelect) Store.toggleMulti(kind, d.item || d.room);
      else Store.select(kind, d.item || d.room);
      return;
    }
    if (!S.view.multiSelect) Store.select(null);
  }

  /* Two taps in the same place open the properties of what was tapped. It
   * matters only where the inspector is a drawer — a narrow screen — and there
   * it replaces a trip to the top bar with the gesture every touch UI already
   * uses for "tell me more about this". */
  function tapAgain() {
    /* Press to press, on the event's own clock — see `press` above. */
    const again = lastTap && press.t - lastTap.t < 400
      && Math.hypot(press.x - lastTap.x, press.y - lastTap.y) < 28;
    lastTap = { t: press.t, x: press.x, y: press.y };
    if (!again) return;
    const d = (press.target && press.target.dataset) || {};
    if (d.item || d.room || d.opening || d.roomLabel || d.labelResize) onInspect();
  }

  function beginInner(ev) {
    /* Alt-drag pans from BARE FLOOR only.
     *
     * It used to pan from anywhere, which quietly made Alt unreachable by every
     * drag in this file: the guard ran before the target was looked at, so an
     * Alt-press on a marker, a room or a handle became a pan. That is why "hold
     * Alt to ignore the alignment guides" — promised in the gesture catalogue,
     * and implemented right there in the item drag — had never once happened.
     * The same trap was about to swallow the axis lock's escape hatch.
     *
     * Panning loses nothing: the middle button, the space bar and the H tool
     * all still pan from anywhere over anything, and Alt still does on empty
     * floor, which is where you reach for it. */
    const altPan = ev.button === 0 && ev.altKey && isBareFloor(ev.target);
    if (ev.button === 1 || S.tool === 'pan' || spaceHeld || altPan) {
      startPan(ev);
      return;
    }
    if (ev.button !== 0) return;

    /* Touch, Select tool, and the press did not land on what is already
     * selected: the finger moves the PLAN, and a press that turns out not to
     * have moved selects whatever was under it after all.
     *
     * A mouse can hover, so it can see what it is about to grab; a finger
     * cannot, and a plan drawn edge to edge is nothing but grabbable things.
     * Making "drag anything you touch" the default on a tablet means every
     * attempt to look at the other end of the house moves a room a few inches
     * instead — silently, because the finger is on top of the evidence. Tap to
     * pick it up first, then drag it. Turning Multi on restores the box-select
     * drag, which is the one other thing an empty-floor drag could mean. */
    if (ev.pointerType === 'touch' && S.tool === 'select' && !onSelectedHandleOrBody(ev.target)
      && !(S.view.multiSelect && isBareFloor(ev.target))) {
      startPan(ev, ev.target);
      return;
    }

    const ft = feetAt(ev);
    const raw = feetAt(ev, false);
    const target = ev.target;

    /* Placing stays armed on purpose (see placeArmed) so ten of the same
     * fixture don't need ten trips to the palette — but that used to mean the
     * ONE thing you just placed was untouchable until you left Place and
     * clicked Select: its resize/rotate handles were drawn (drawSelection()
     * doesn't care what tool is active) but unreachable, because this check
     * fired before the code that reads them ever ran. Grabbing a handle, or
     * the body, of the CURRENTLY SELECTED item/room now falls through to that
     * code instead of stamping a new copy on top of it; clicking anywhere
     * else while armed still places, unchanged. */
    if (S.tool === 'place' && S.armed && !onSelectedHandleOrBody(target)) { placeArmed(ft); return; }

    if (S.tool === 'rect') {
      drag = { mode: 'rect', from: ft };
      try { svg.setPointerCapture(ev.pointerId); } catch {}
      return;
    }

    if (S.tool === 'poly') { polyPress(ev, ft); return; }

    if (S.tool === 'aperture') {
      const hit = nearestEdge(raw, 1.5);
      if (hit) placeAperture(hit);
      else toast('Click closer to a wall — an opening has to sit on one.', true);
      return;
    }

    /* select tool */
    if (target.dataset?.roomLabel || target.dataset?.labelResize) {
      const id = target.dataset.roomLabel || target.dataset.labelResize;
      const room = Store.floor().rooms.find(r => r.id === id);
      if (!room) return;
      const centre = labelCentre(room), pt = toScene(ev), P = scene.projector;
      drag = { mode: target.dataset.labelResize ? 'label-resize' : 'label', id,
        before: Store.clone(room), grabFt: raw, origin: centre,
        radius: Math.max(1, Math.hypot(pt.x - P.X(centre[0]), pt.y - P.Y(centre[1]))) };
      Store.select('room', id, 'label');
      try { svg.setPointerCapture(ev.pointerId); } catch {}
      return;
    }
    if (target.dataset && target.dataset.vertex !== undefined) {
      const room = Store.selected();
      drag = { mode: 'vertex', index: +target.dataset.vertex, room: room.id, before: Store.clone(room),
        walls: wallOpenings(Store.floor(), room), lastOk: PlanScene.roomPoints(room)[+target.dataset.vertex].slice() };
      drag.grab = [drag.lastOk[0] - raw.x, drag.lastOk[1] - raw.y];
      drag.ops = drag.walls;
      try { svg.setPointerCapture(ev.pointerId); } catch {}
      return;
    }
    if (target.dataset && target.dataset.rotate !== undefined) {
      const item = (Store.floor().items || []).find((i) => i.id === target.dataset.rotate);
      if (item) {
        item.props = item.props || {};
        drag = { mode: 'rotate', id: item.id, before: item.props.rot };
        try { svg.setPointerCapture(ev.pointerId); } catch {}
      }
      return;
    }
    if (target.dataset && target.dataset.resize !== undefined) {
      const item = (Store.floor().items || []).find((i) => i.id === target.dataset.resize);
      const type = item ? (PlanScene.resolveType(S.library, item) || {}) : null;
      const rz = resizeSpec(type);
      if (item && rz) {
        item.props = item.props || {};
        drag = rz.box
          ? { mode: 'resize-box', id: item.id, before: Store.clone(item), box: furnitureBox(item, type), dx: Number(target.dataset.dx), dy: Number(target.dataset.dy) }
          : { mode: 'resize', id: item.id, prop: rz.prop, before: item.props[rz.prop],
            /* Which axis this handle drags, read off the handle rather than
             * inferred from the direction the pointer ends up going. */
            axis: target.dataset.axis || null,
            before2: rz.prop2 ? item.props[rz.prop2] : undefined };
        try { svg.setPointerCapture(ev.pointerId); } catch {}
      }
      return;
    }
    if (target.dataset && target.dataset.opening) {
      Store.select('opening', target.dataset.opening);
      /* BDH: the shade's button drags like a pin; a tap only selects. */
      const op = target.dataset.shadeButton ? (Store.floor().openings || []).find((o) => String(o.id) === target.dataset.opening) : null;
      const sh = op && op.bdh && op.bdh.shade;
      if (sh) {
        drag = { mode: 'shade', op, grabFt: raw, origin: Array.isArray(sh.at) ? sh.at.slice() : null };
        try { svg.setPointerCapture(ev.pointerId); } catch {}
      }
      return;
    }
    if (target.dataset && target.dataset.item) {
      const item = (Store.floor().items || []).find((i) => i.id === target.dataset.item);
      /* Shift toggles membership and stops there — no drag starts on the same
       * click, the same split every other editor in this genre makes between
       * "change what's selected" and "move what's selected". A plain click on
       * a member of the CURRENT multi-selection keeps the whole group picked
       * (dragging moves all of it); anywhere else, a plain click behaves
       * exactly as it always did — replace the selection with just this. */
      if (ev.shiftKey || S.view.multiSelect) { Store.toggleMulti('item', item.id); return; }
      if (S.multi.length > 1 && Store.isMulti('item', item.id)) {
        beginGroupDrag(raw, ev);
        return;
      }
      Store.select('item', item.id);
      drag = { mode: 'item', id: item.id, grabFt: raw, origin: item.at.slice() };
      try { svg.setPointerCapture(ev.pointerId); } catch {}
      return;
    }
    if (target.dataset && target.dataset.room) {
      const room = (Store.floor().rooms || []).find((r) => r.id === target.dataset.room);
      if (ev.shiftKey || S.view.multiSelect) { Store.toggleMulti('room', room.id); return; }
      if (S.multi.length > 1 && Store.isMulti('room', room.id)) {
        beginGroupDrag(raw, ev);
        return;
      }
      Store.select('room', room.id);
      drag = { mode: 'room', id: room.id, grabFt: raw, before: Store.clone(room), ops: openingsOf(Store.floor(), new Set([room.id])) };
      try { svg.setPointerCapture(ev.pointerId); } catch {}
      return;
    }
    /* Empty canvas, Select tool: a drag from here is a marquee, a plain click
     * is the deselect-everything it always was — `end()` tells them apart by
     * whether the marquee ever grew past a few pixels. */
    drag = { mode: 'marquee', from: raw, shift: ev.shiftKey || S.view.multiSelect };
    try { svg.setPointerCapture(ev.pointerId); } catch {}
  }

  /* One drag origin snapshot per member, the multi-item generalisation of the
   * single-item/room drag's own `origin`/`before` field — everything moves by
   * the SAME delta from its OWN start, not from the pointer's start, which is
   * what keeps a group's shape intact while dragging it. */
  function beginGroupDrag(raw, ev) {
    const floor = Store.floor();
    const members = S.multi.map(({ kind, id }) => {
      const obj = kind === 'room' ? (floor.rooms || []).find((r) => r.id === id) : (floor.items || []).find((i) => i.id === id);
      return obj ? { kind, id, before: Store.clone(obj) } : null;
    }).filter(Boolean);
    if (!members.length) return;
    drag = { mode: 'group', grabFt: raw, members,
      ops: openingsOf(floor, new Set(members.filter((m) => m.kind === 'room').map((m) => m.id)),
        new Set(members.filter((m) => m.kind === 'item').map((m) => m.id))) };
    try { svg.setPointerCapture(ev.pointerId); } catch {}
  }

  function move(ev) {
    /* BDH: a mouse that comes back with no button down was let go somewhere
     * this canvas never heard about. */
    if (drag && ev.pointerType === 'mouse' && ev.buttons === 0 && pointers.has(ev.pointerId)) {
      pointers.delete(ev.pointerId); settle(); return;
    }
    if (Math.hypot(ev.clientX - press.x, ev.clientY - press.y) > SLOP_PX()) cancelHold();
    if (contextHeld) return;
    if (drag?.mode === 'annotation' && pointers.size === 1) {
      if (Math.hypot(ev.clientX - press.x, ev.clientY - press.y) <= SLOP_PX() && !drag.moved) return;
      const at = feetAt(ev, false), note = (Store.floor().annotations || []).find(n => n.id === drag.id);
      if (note) { drag.moved = true; note.at = [Store.snap(drag.before[0] + at.x - drag.start.x), Store.snap(drag.before[1] + at.y - drag.start.y)]; requestPaint(); }
      return;
    }
    const held = pointers.get(ev.pointerId);
    if (held) { held.x = ev.clientX; held.y = ev.clientY; }

    /* A pinch pans and zooms at once, because fingers do both at once and
     * separating them makes the plan lurch. The centre of the pinch is the
     * anchor for the zoom AND the handle for the pan: whatever was between
     * the two fingers stays between them. */
    if (gesture) {
      const pts = [...pointers.values()];
      if (pts.length < 2) return;
      const [a, b] = pts;
      const dist = Math.hypot(a.x - b.x, a.y - b.y) || 1;
      const mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
      wrap.scrollLeft -= mid.x - gesture.mid.x;
      wrap.scrollTop -= mid.y - gesture.mid.y;
      gesture.mid = mid;
      /* `light`: the scene is not rebuilt per frame. The viewBox is in scene
       * units, so the element's own width and height ARE the zoom — a full
       * PlanScene.build at 60 fps on a tablet buys nothing but a stutter, and
       * the one repaint when the fingers lift corrects the overlay. */
      zoomTo(gesture.zoom * (dist / gesture.dist), mid, true);
      return;
    }

    const raw = feetAt(ev, false);
    const room = Store.floor() ? PlanScene.roomAt(Store.floor(), raw.x, raw.y) : null;
    onStatus({ x: raw.x, y: raw.y, room: room ? room.name : '' });

    if (!drag) {
      if (S.tool === 'poly' && polyPts) drawPolyGhost(polyCursorAt(ev));
      else if (S.tool === 'aperture') {
        const hit = nearestEdge(raw, 1.5);
        if (hit) {
          const P = projector();
          ghost(el('line', {
            x1: P.X(hit.edge.a[0]), y1: P.Y(hit.edge.a[1]),
            x2: P.X(hit.edge.b[0]), y2: P.Y(hit.edge.b[1]), class: 'edge-hi',
          }));
        } else ghost(null);
      } else updateMeasureHover(raw);
      return;
    }

    if (drag.mode === 'pan') {
      wrap.scrollLeft = drag.sl - (ev.clientX - drag.sx);
      wrap.scrollTop = drag.st - (ev.clientY - drag.sy);
      if (Math.hypot(ev.clientX - drag.sx, ev.clientY - drag.sy) > SLOP_PX()) drag.moved = true;
      return;
    }

    /* Nothing has moved until the pointer has travelled far enough to mean it.
     * A mouse click is steady to a pixel or two; a tap is not steady to nine,
     * so without this every tap on a marker nudged it and left an undo entry
     * saying so — and the plan drifted a few thousandths of a foot at a time
     * under someone who thought they were only looking. */
    if (!drag.past) {
      if (Math.hypot(ev.clientX - press.x, ev.clientY - press.y) < SLOP_PX()) return;
      drag.past = true;
    }

    const ft = feetAt(ev);
    const P = projector();

    if (drag.mode === 'label' || drag.mode === 'label-resize') {
      /* Resizing measures against the chip as last DRAWN (keepLabelOnFloor
       * reads its box), and the previous step's size may still be waiting
       * for its frame — so this one drag paints every step, as before. */
      if (drag.mode === 'label-resize') flushPaint();
      const label = Store.floor().rooms.find(r => r.id === drag.id);
      const oldScale = drag.before.chip_scale || 1;
      const pt = toScene(ev);
      const scale = drag.mode === 'label' ? oldScale : Math.max(.25, Math.min(4, oldScale *
        Math.hypot(pt.x - P.X(drag.origin[0]), pt.y - P.Y(drag.origin[1])) / drag.radius));
      const at = drag.mode === 'label'
        ? [drag.origin[0] + raw.x - drag.grabFt.x, drag.origin[1] + raw.y - drag.grabFt.y] : drag.origin;
      label.chip_at = keepLabelOnFloor(label, at, scale);
      if (drag.mode === 'label-resize') label.chip_scale = scale;
      drag.moved = true;
      requestPaint();
      return;
    }

    if (drag.mode === 'rect') {
      const x = Math.min(drag.from.x, ft.x), y = Math.min(drag.from.y, ft.y);
      const w = Math.abs(ft.x - drag.from.x), h = Math.abs(ft.y - drag.from.y);
      /* BDH: the room's size, live, in the middle of the band (#29). */
      const g = el('g', {});
      g.appendChild(el('rect', { x: P.X(x), y: P.Y(y), width: P.S(w), height: P.S(h), class: 'ghost' }));
      if (w > 0 && h > 0 && window.BDHEditor && BDHEditor.fmtFt) {
        const z = S.view.zoom || 1;
        const t = el('text', { x: P.X(x + w / 2), y: P.Y(y + h / 2), 'text-anchor': 'middle', 'dominant-baseline': 'central',
          'font-size': 17 / z, 'font-family': 'Arial, sans-serif', 'font-weight': 700, fill: '#f4f7fb', stroke: '#0b1018', 'stroke-width': 6 / z, 'stroke-linejoin': 'round',
          'paint-order': 'stroke', 'pointer-events': 'none', 'data-rect-size': '' });
        t.textContent = BDHEditor.fmtFt(w) + ' \u00d7 ' + BDHEditor.fmtFt(h);
        g.appendChild(t);
      }
      ghost(g);
      onStatus({ x: raw.x, y: raw.y, room: `${w.toFixed(2)}' × ${h.toFixed(2)}'` });
      return;
    }

    if (drag.mode === 'shade') {
      /* Whole inches, as the server keeps them. */
      const sh = drag.op.bdh && drag.op.bdh.shade;
      if (!sh) return;
      const o = drag.origin || [0, 0];
      const in12 = (v) => Math.round(v * 12) / 12;
      sh.at = [in12(o[0] + raw.x - drag.grabFt.x), in12(o[1] + raw.y - drag.grabFt.y)];
      drag.moved = true;
      requestPaint();
      return;
    }

    if (drag.mode === 'item') {
      const raw0 = { dx: ft.x - Store.snap(drag.grabFt.x), dy: ft.y - Store.snap(drag.grabFt.y) };
      const lk = applyLock(drag, raw0.dx, raw0.dy, ev, drag.origin, true);
      const dx = lk.dx, dy = lk.dy;
      const item = (Store.floor().items || []).find((i) => i.id === drag.id);
      let nx = drag.origin[0] + dx, ny = drag.origin[1] + dy;
      /* Alt suppresses it for the one time you genuinely want "not quite
       * aligned" — the same modifier Figma and friends use for the same
       * reason, so it costs nothing to learn twice. */
      if (!ev.altKey) {
        const snapped = snapAlign(nx, ny, alignCandidates(new Set([drag.id]), new Set()), P);
        nx = snapped.x; ny = snapped.y;
        alignGuides = (snapped.guideX !== null || snapped.guideY !== null) ? snapped : null;
      } else alignGuides = null;
      /* BDH: furniture sits flush against a wall's inner face (bdh-editor.js). */
      if ((item.kind || (PlanScene.resolveType(S.library, item) || {}).kind) === 'furniture'
          && !ev.altKey && window.BDHSnap) {
        let walls = null;
        try { walls = scene && scene.walls; } catch { walls = null; }
        const hugged = BDHSnap.hug(item, nx, ny, walls, P.S(1));
        nx = hugged.x; ny = hugged.y;
      }
      /* BDH: an axis the pointer has not moved along stays where it was, so
       * the alignment and wall snaps can't drag a sideways move up or down. */
      if (dx === 0) nx = drag.origin[0];
      if (dy === 0) ny = drag.origin[1];
      item.at = [round4(nx), round4(ny)];
      drag.moved = true;
      requestPaint();
      return;
    }

    if (drag.mode === 'resize-box') {
      const item = Store.floor().items.find(i => i.id === drag.id);
      if (!item) return;
      const next = resizedBox(drag.box, drag.dx, drag.dy, ft.x, ft.y, ev.shiftKey);
      item.at = next.at;
      Object.assign(item.props, { w: next.w, h: next.h });
      drag.moved = true;
      const pt = toScene(ev), guides = guidesCfg();
      dimLabel = guides.enabled ? { x: pt.x + 14, y: pt.y - 14, text: `${fmtDist(next.w, guides.units)} × ${fmtDist(next.h, guides.units)}` } : null;
      requestPaint();
      return;
    }
    if (drag.mode === 'resize') {
      const item = (Store.floor().items || []).find((i) => i.id === drag.id);
      const type = PlanScene.resolveType(S.library, item) || {};
      const rz = resizeSpec(type);
      if (!item || !rz) return;
      const P = projector();
      const pt = toScene(ev);
      const mcx = P.X(item.at[0]), mcy = P.Y(item.at[1]);
      item.props = item.props || {};
      const fmtOne = (v, spec) => (spec.unit === 'ft' ? fmtDist(v, guidesCfg().units) : `${v} px`);
      if (drag.axis && rz.prop2) {
        /* Two axes: the handle you grabbed decides WHICH one moves, and the
         * pointer is measured in the object's own frame — otherwise a board
         * turned ninety degrees would have its width dragged by the handle that
         * visibly moves its depth. */
        const rot = item.props.rot ?? type.defaults?.rot ?? 0;
        const [lx, ly] = turned(pt.x - mcx, pt.y - mcy, -rot);
        const onX = drag.axis === 'x';
        const spec = onX ? rz : rz.spec2;
        const prop = onX ? rz.prop : rz.prop2;
        const other = onX ? rz.prop2 : rz.prop;
        const otherSpec = onX ? rz.spec2 : rz;
        const wasThis = Number(onX ? drag.before : drag.before2);
        const wasOther = Number(onX ? drag.before2 : drag.before);
        item.props[prop] = radiusToProp(Math.abs(onX ? lx : ly), spec, P);
        /* Shift keeps the proportions, the same meaning it already has on a
         * furniture box drag. The ratio is taken in the properties' OWN units,
         * so the two axes stay in step whether they are feet or pixels and
         * whichever handle was grabbed. */
        if (ev.shiftKey && wasThis > 0 && wasOther > 0) {
          item.props[other] = clampProp((wasOther * item.props[prop]) / wasThis, otherSpec);
        }
        drag.moved = true;
        const guides = guidesCfg();
        const text = `${fmtOne(item.props[rz.prop], rz)} × ${fmtOne(item.props[rz.prop2], rz.spec2)}`;
        dimLabel = guides.enabled ? { x: pt.x + 14, y: pt.y - 14, text } : null;
        requestPaint();
        onStatus({ x: raw.x, y: raw.y, room: text });
        return;
      }
      /* Distance from the centre to the pointer IS the new radius — whichever
       * of the four handles was grabbed, so the marker follows the finger
       * rather than the handle's own axis. */
      const R = Math.hypot(pt.x - mcx, pt.y - mcy);
      item.props[rz.prop] = radiusToProp(R, rz, P);
      drag.moved = true;
      const guides = guidesCfg();
      dimLabel = guides.enabled
        ? { x: pt.x + 14, y: pt.y - 14, text: rz.unit === 'ft' ? fmtDist(item.props[rz.prop], guides.units) : `${item.props[rz.prop]} px` }
        : null;
      requestPaint();
      onStatus({ x: raw.x, y: raw.y, room: `${item.props[rz.prop]}${rz.unit === 'ft' ? ' ft' : ' px'}` });
      return;
    }

    if (drag.mode === 'rotate') {
      const item = (Store.floor().items || []).find((i) => i.id === drag.id);
      const type = PlanScene.resolveType(S.library, item) || {};
      const [cx, cy] = rotationCentre(item, type, P);
      const pt = toScene(ev);
      // atan2(dx, -dy): screen degrees, 0 up, clockwise positive.
      let deg = norm360(Math.atan2(pt.x - cx, cy - pt.y) * 180 / Math.PI - frontAngle(item, type));
      // Shift snaps to the eight-plus-in-betweens most things actually sit at.
      if (ev.shiftKey) deg = norm360(Math.round(deg / 15) * 15);
      item.props = item.props || {};
      item.props.rot = deg;
      drag.moved = true;
      requestPaint();
      onStatus({ x: raw.x, y: raw.y, room: `${deg}°` });
      return;
    }

    if (drag.mode === 'room') {
      const lkR = applyLock(drag, ft.x - Store.snap(drag.grabFt.x), ft.y - Store.snap(drag.grabFt.y), ev, [drag.grabFt.x, drag.grabFt.y], true);
      const dx = lkR.dx, dy = lkR.dy;
      const room = (Store.floor().rooms || []).find((r) => r.id === drag.id);
      const b = drag.before;
      if (b.shape === 'poly' && b.points) room.points = b.points.map((p) => [round4(p[0] + dx), round4(p[1] + dy)]);
      else room.rect = [round4(b.rect[0] + dx), round4(b.rect[1] + dy), b.rect[2], b.rect[3]];
      carryOpenings(drag.ops, dx, dy);
      drag.moved = true;
      requestPaint();
      return;
    }

    if (drag.mode === 'vertex') {
      const room = (Store.floor().rooms || []).find((r) => r.id === drag.room);
      const pts = PlanScene.roomPoints(drag.before).map((p) => p.slice());
      /* Locked on the HANDLE, not on the delta. A rect vertex drag re-derives
       * the whole rectangle from this corner and its opposite, so pinning the
       * corner's x is what "change the height only" actually means here —
       * pinning the delta's x would be a different and wrong thing. */
      const start = PlanScene.roomPoints(drag.before)[drag.index];
      /* BDH: a corner follows the pointer on both axes, snapped on each on
       * its own; Shift holds it to one axis. The latch (applyLock's corner
       * mode) caught whichever way the first few pixels went, so a diagonal
       * resize went down or left but not both, or was forced onto 45°. */
      /* BDH: by how far the pointer went from where it grabbed the handle,
       * so a press anywhere on the 48 px target doesn't jump the corner to
       * the pointer; snapped on each axis. */
      const g = drag.grab || [0, 0];
      const at = { x: Store.snap(raw.x + g[0]), y: Store.snap(raw.y + g[1]) };
      const locked = applyLock(drag, at.x - start[0], at.y - start[1], ev, start, true);
      pts[drag.index] = [start[0] + locked.dx, start[1] + locked.dy];
      /* Onto a neighbour's corner or wall, unless Alt says "not quite" — or
       * the drag is locked to an axis, which a snap would pull it off. */
      const snapped = !ev.altKey && !locked.axis
        ? snapVertex(pts[drag.index][0], pts[drag.index][1], Store.floor().rooms, drag.room, P) : null;
      if (snapped) pts[drag.index] = [round4(snapped.x), round4(snapped.y)];
      alignGuides = snapped;
      /* BDH: a rect's corner stays on its own side of the anchor corner
       * (the opposite one), at least MIN_SIDE away. Upstream let it pass
       * through and flip the room, and a fast move past the anchor then
       * skipped the stop below: the walls got long again on the far side. */
      if (room.shape !== 'poly') {
        const anc = PlanScene.roomPoints(drag.before)[(drag.index + 2) % 4];
        const own = [Math.sign(start[0] - anc[0]) || 1, Math.sign(start[1] - anc[1]) || 1];
        const p = pts[drag.index];
        for (const k of [0, 1]) {
          if ((p[k] - anc[k]) * own[k] < MIN_SIDE) p[k] = round4(anc[k] + own[k] * MIN_SIDE);
        }
      }
      /* BDH: a door or window stays where it is in the house. If the wall it
       * is on would get shorter than it, the corner stops there. */
      const shapeAt = (pt) => {
        const p2 = pts.map((p) => p.slice());
        p2[drag.index] = [round4(pt[0]), round4(pt[1])];
        if (room.shape === 'poly') return { shape: 'poly', points: p2 };
        const opp = p2[(drag.index + 2) % 4];
        const x = Math.min(p2[drag.index][0], opp[0]), y = Math.min(p2[drag.index][1], opp[1]);
        return { shape: 'rect', rect: [round4(x), round4(y), round4(Math.abs(p2[drag.index][0] - opp[0])), round4(Math.abs(p2[drag.index][1] - opp[1]))] };
      };
      const fits = (pt) => !!placeOpenings(Object.assign({}, room, shapeAt(pt)), drag.walls, true);
      let want = pts[drag.index];
      if (drag.walls.length && !fits(want)) {
        const q = drag.lastOk;
        const bisect = (at) => { let lo = 0, hi = 1; for (let k = 0; k < 24; k++) { const m = (lo + hi) / 2; if (fits(at(m))) lo = m; else hi = m; } return at(lo); };
        if (fits([q[0], want[1]])) want = bisect((m) => [q[0] + (want[0] - q[0]) * m, want[1]]);
        else if (fits([want[0], q[1]])) want = bisect((m) => [want[0], q[1] + (want[1] - q[1]) * m]);
        else want = bisect((m) => [q[0] + (want[0] - q[0]) * m, q[1] + (want[1] - q[1]) * m]);
        alignGuides = null;
      }
      drag.lastOk = want.slice();
      pts[drag.index] = [round4(want[0]), round4(want[1])];
      const ftx = pts[drag.index][0], fty = pts[drag.index][1];
      if (room.shape === 'poly') {
        room.points = pts;
      } else {
        /* Dragging a rect's corner keeps it a rect: the opposite corner is the
         * anchor. Turning it into a polygon on the first nudge would be a
         * nasty surprise — a rect room is what the legacy exporter can carry
         * losslessly, so it stays one unless you explicitly convert it. */
        const opp = pts[(drag.index + 2) % 4];
        const x = Math.min(ftx, opp[0]), y = Math.min(fty, opp[1]);
        room.rect = [round4(x), round4(y), round4(Math.abs(ftx - opp[0])), round4(Math.abs(fty - opp[1]))];
      }
      placeOpenings(room, drag.walls, false);
      drag.moved = true;
      const guides = guidesCfg();
      if (guides.enabled) {
        const [, , w, h] = PlanScene.roomBBox(room);
        const pt = toScene(ev);
        dimLabel = { x: pt.x + 14, y: pt.y - 14, text: `${fmtDist(w, guides.units)} × ${fmtDist(h, guides.units)}` };
      } else dimLabel = null;
      requestPaint();
      return;
    }

    if (drag.mode === 'group') {
      const lkG = applyLock(drag, ft.x - Store.snap(drag.grabFt.x), ft.y - Store.snap(drag.grabFt.y), ev, [drag.grabFt.x, drag.grabFt.y], true);
      const dx = lkG.dx, dy = lkG.dy;
      const floor = Store.floor();
      /* Alignment for a group snaps the GROUP's own bounding-box centre, not
       * any one member's — dragging five things and having the group jump
       * because the third one you happened to grab lined up with something
       * would be far stranger than one item doing the same thing alone. */
      let sx = Infinity, sy = Infinity, ex = -Infinity, ey = -Infinity;
      const ids = new Set(), roomIds = new Set();
      for (const m of drag.members) {
        if (m.kind === 'item') {
          ids.add(m.id);
          const [x, y] = m.before.at;
          sx = Math.min(sx, x + dx); ex = Math.max(ex, x + dx);
          sy = Math.min(sy, y + dy); ey = Math.max(ey, y + dy);
        } else {
          roomIds.add(m.id);
          const [bx, by, bw, bh] = m.before.shape === 'poly' ? PlanScene.roomBBox({ shape: 'poly', points: m.before.points }) : m.before.rect;
          sx = Math.min(sx, bx + dx); ex = Math.max(ex, bx + bw + dx);
          sy = Math.min(sy, by + dy); ey = Math.max(ey, by + bh + dy);
        }
      }
      const gcx = (sx + ex) / 2, gcy = (sy + ey) / 2;
      let adx = dx, ady = dy;
      if (!ev.altKey) {
        const snapped = snapAlign(gcx, gcy, alignCandidates(ids, roomIds), P);
        adx = dx + (snapped.x - gcx);
        ady = dy + (snapped.y - gcy);
        alignGuides = (snapped.guideX !== null || snapped.guideY !== null) ? snapped : null;
      } else alignGuides = null;
      if (dx === 0) adx = 0;
      if (dy === 0) ady = 0;
      for (const m of drag.members) {
        if (m.kind === 'item') {
          const item = (floor.items || []).find((i) => i.id === m.id);
          item.at = [round4(m.before.at[0] + adx), round4(m.before.at[1] + ady)];
        } else {
          const room = (floor.rooms || []).find((r) => r.id === m.id);
          if (m.before.shape === 'poly' && m.before.points) room.points = m.before.points.map((p) => [round4(p[0] + adx), round4(p[1] + ady)]);
          else room.rect = [round4(m.before.rect[0] + adx), round4(m.before.rect[1] + ady), m.before.rect[2], m.before.rect[3]];
        }
      }
      carryOpenings(drag.ops, adx, ady);
      drag.moved = true;
      requestPaint();
      return;
    }

    if (drag.mode === 'marquee') {
      const x = Math.min(drag.from.x, ft.x), y = Math.min(drag.from.y, ft.y);
      const w = Math.abs(ft.x - drag.from.x), h = Math.abs(ft.y - drag.from.y);
      drag.rect = [x, y, w, h];
      drag.moved = drag.moved || Math.max(P.S(w), P.S(h)) > 3;
      ghost(el('rect', { x: P.X(x), y: P.Y(y), width: P.S(w), height: P.S(h), class: 'marquee' }));
      return;
    }
  }

  function end(ev) {
    try { endDrag(ev); } finally { released(); }
  }

  /* BDH: autosave waits while something is being dragged: the project is
   * edited live during a drag, and a save that fired then (a timer left over
   * from an earlier edit) wrote positions nobody had let go of. main.js asks
   * `busy()` and is called back when the drag commits or is dropped. The
   * shell's own handle drags (the wall screen, the trace photo) hold it too. */
  let saveHolds = 0;
  const releaseHooks = [];
  function busy() {
    return saveHolds > 0 || !!gesture || !!(drag && !['pan', 'marquee', 'rect'].includes(drag.mode));
  }
  function released() {
    if (busy()) return;
    /* BDH: a drag settled by a change the Store is still making (an undo, a
     * rename) lets go when that change is done (Store.afterChange). */
    if (Store.changing && Store.changing()) return;
    for (const f of releaseHooks.slice()) { try { f(); } catch (e) { /* a hook must not break the canvas */ } }
  }
  function holdSave(on) {
    saveHolds = Math.max(0, saveHolds + (on ? 1 : -1));
    released();
  }
  /* BDH: the one way a drag that lost its pointer ends: a pointerup that went
   * somewhere this element never saw (the stale-pointer check in begin),
   * lost pointer capture, a mouse that comes back with no button down, or a
   * long press opening the menu. A drag that moved something is committed
   * as one undo step, exactly as a pointerup would; one that hadn't is
   * dropped. Only then is autosave let go, so a save never carries a move
   * that has no undo entry. */
  function settle() {
    cancelHold();
    if (gesture) { gesture = null; svg.classList.remove('panning'); }
    const d = drag;
    if (d && d.moved && !['pan', 'marquee', 'rect'].includes(d.mode)) {
      endDrag({ pointerId: -1, type: 'pointerup', settle: true });
    } else if (d) {
      drag = null;
      if (d.mode === 'marquee' || d.mode === 'rect') ghost(null);
      svg.classList.remove('panning');
      alignGuides = null; lockGuide = null; dimLabel = null;
      if (d.moved) { paint(); drawSelection(); }
    }
    released();
  }
  /* BDH: the floor a drag began on. Switching floors (a second finger on a
   * floor tab), a project that arrives from elsewhere or an undo all swap
   * what the drag is editing or how the pointer maps to feet, and the next
   * pointer move would land on the wrong floor in the wrong place. The drag
   * is settled first, on its own floor, where it was last drawn; one whose
   * floor is gone with the old project is dropped. Events after that find
   * no drag and do nothing. */
  let dragFloor = null;
  function onStoreChange(reason) {
    if (polyPts && ((reason === 'tool' && S.tool !== 'poly') || ['floor', 'remote', 'project'].includes(reason))) cancelPoly();
    if (!drag || !['floor', 'remote', 'project'].includes(reason)) return;
    const alive = !!dragFloor && !!S.project && (S.project.floors || []).includes(dragFloor);
    if (!alive) {
      const d = drag; drag = null;
      if (d.mode === 'marquee' || d.mode === 'rect') ghost(null);
      svg.classList.remove('panning');
      alignGuides = null; lockGuide = null; dimLabel = null;
      released();
      return;
    }
    if (reason === 'project') return;
    const now = S.activeFloorId;
    S.activeFloorId = dragFloor.id;
    try { settle(); } finally { S.activeFloorId = now; }
    if (now !== dragFloor.id) Store.emit('floor');
  }
  /* BDH: the Store asks before it snapshots or replaces the project (an
   * edit from a panel or the keyboard, an undo or redo, a project from
   * elsewhere) while a drag is going on. The drag is committed first, on
   * its own floor, as one undo step, exactly as letting go would; the
   * change then lands on top of it. Afterwards the drag is over: later
   * pointer moves find no drag and do nothing. */
  function settleBeforeChange() {
    if (drag) onStoreChange('remote');
    else if (gesture) settle();
  }

  function endDrag(ev) {
    cancelHold();
    pointers.delete(ev.pointerId);
    if (contextHeld) { contextHeld = false; return; }
    if (drag?.mode === 'annotation') {
      const d = drag; drag = null;
      const note = (Store.floor().annotations || []).find(n => n.id === d.id);
      if (!note) return;
      const after = note.at.slice(); note.at = d.before;
      if (ev.type === 'pointercancel') { paint(); drawSelection(); return; }
      if (d.moved) Store.mutate(() => { note.at = after; }, 'move note');
      else NotesUI.edit(d.id);
      try { svg.releasePointerCapture(ev.pointerId); } catch {}
      return;
    }

    /* A pinch ends when it stops being two fingers. The finger still down does
     * NOT become a drag — lifting one of two is a release, not the start of
     * something new — so nothing begins again until the canvas is clear. */
    if (gesture) {
      if (pointers.size < 2) {
        gesture = null;
        svg.classList.remove('panning');
        paint();
        drawSelection();
      }
      return;
    }

    svg.classList.remove('panning');
    if (!drag) return;
    const d = drag; drag = null;
    alignGuides = null;
    lockGuide = null;
    dimLabel = null;
    try { svg.releasePointerCapture(ev.pointerId); } catch {}

    if (d.mode === 'pan') {
      /* The touch press that turned out not to be a pan. See tapSelect. */
      if (d.tap && !d.moved && !ev.settle) { tapSelect(d.tap); tapAgain(); }
      return;
    }
    if (touching() && !d.past && !ev.settle) tapAgain();

    if ((d.mode === 'label' || d.mode === 'label-resize') && d.moved) {
      const room = Store.floor().rooms.find(r => r.id === d.id);
      const after = Store.clone(room);
      for (const key of ['chip_at', 'chip_scale']) {
        if (d.before[key] === undefined) delete room[key]; else room[key] = d.before[key];
      }
      Store.mutate(() => Object.assign(room, after), d.mode === 'label' ? 'move room label' : 'resize room label');
      return;
    }

    if (d.mode === 'rect') {
      const ft = feetAt(ev);
      const x = Math.min(d.from.x, ft.x), y = Math.min(d.from.y, ft.y);
      const w = Math.abs(ft.x - d.from.x), h = Math.abs(ft.y - d.from.y);
      ghost(null);
      if (w < 0.5 || h < 0.5) { toast('Too small — drag a bigger rectangle.', true); return; }
      const name = `Room ${(Store.floor().rooms || []).length + 1}`;
      const id = Store.newRoomId(name);
      Store.mutate((p) => {
        Store.floor().rooms.push({
          id, name, _autoId: true, shape: 'rect',
          rect: [round4(x), round4(y), round4(w), round4(h)],
          points: null, floor: 'default', outdoor: false, noLabel: false,
          chip_at: null, chip_rotate: 0, part_of: null,
        });
      }, 'draw room');
      Store.select('room', id);
      Store.setTool('select');
      return;
    }

    /* A move/resize is committed as ONE undo entry at pointer-up. During the
     * drag the project is edited live so the drawing follows the finger; the
     * snapshot taken here is the pre-drag state, restored from `before`. */
    if (d.mode === 'rotate' && d.moved) {
      const item = Store.floor().items.find((i) => i.id === d.id);
      const after = item.props.rot;
      item.props.rot = d.before;
      Store.mutate(() => { item.props.rot = after; }, 'rotate');
      return;
    }

    if (d.mode === 'resize-box' && d.moved) {
      const item = Store.floor().items.find(i => i.id === d.id);
      const after = Store.clone(item);
      Object.assign(item, d.before);
      Store.mutate(() => Object.assign(item, after), 'resize furniture');
      return;
    }
    if (d.mode === 'resize' && d.moved) {
      const item = Store.floor().items.find((i) => i.id === d.id);
      const after = item.props[d.prop];
      item.props[d.prop] = d.before;
      Store.mutate(() => { item.props[d.prop] = after; }, 'resize');
      return;
    }

    if (d.mode === 'shade' && d.moved) {
      const sh = d.op.bdh && d.op.bdh.shade;
      if (!sh) return;
      const after = sh.at;
      if (d.origin) sh.at = d.origin; else delete sh.at;
      Store.mutate(() => { sh.at = after; }, 'move shade button');
      return;
    }

    if ((d.mode === 'item' || d.mode === 'room' || d.mode === 'vertex') && d.moved) {
      const floor = Store.floor();
      if (d.mode === 'item') {
        const item = floor.items.find((i) => i.id === d.id);
        const after = item.at.slice();
        item.at = d.origin;
        Store.mutate(() => {
          item.at = after;
          // Dropping a marker in a different room re-notes its room, because a
          // stale room label is worse than none: the export writes it verbatim.
          const r = PlanScene.roomAt(floor, after[0], after[1]);
          if (r) item.room = r.id;
        }, 'move marker');
      } else {
        const room = floor.rooms.find((r) => r.id === (d.id || d.room));
        const after = Store.clone(room);
        const opsAfter = (d.ops || []).map(riderAt);
        Object.assign(room, d.before);
        for (const o of d.ops || []) setRider(o, o.at);
        Store.mutate(() => {
          Object.assign(room, after);
          (d.ops || []).forEach((o, i) => setRider(o, opsAfter[i]));
        }, d.mode === 'vertex' ? 'reshape room' : 'move room');
      }
      return;
    }

    /* Same "revert to before, then one Store.mutate reapplies after" shape as
     * the single item/room case above, generalised to N members so a group
     * move is ONE undo entry, not one per member. */
    if (d.mode === 'group' && d.moved) {
      const floor = Store.floor();
      const afters = d.members.map((m) => {
        const obj = m.kind === 'item' ? floor.items.find((i) => i.id === m.id) : floor.rooms.find((r) => r.id === m.id);
        return { kind: m.kind, id: m.id, after: Store.clone(obj) };
      });
      for (const m of d.members) {
        const obj = m.kind === 'item' ? floor.items.find((i) => i.id === m.id) : floor.rooms.find((r) => r.id === m.id);
        Object.assign(obj, m.before);
      }
      const opsAfter = (d.ops || []).map(riderAt);
      for (const o of d.ops || []) setRider(o, o.at);
      Store.mutate(() => {
        (d.ops || []).forEach((o, i) => setRider(o, opsAfter[i]));
        for (const a of afters) {
          const obj = a.kind === 'item' ? floor.items.find((i) => i.id === a.id) : floor.rooms.find((r) => r.id === a.id);
          Object.assign(obj, a.after);
          if (a.kind === 'item') {
            const r = PlanScene.roomAt(floor, obj.at[0], obj.at[1]);
            if (r) obj.room = r.id;
          }
        }
      }, 'move group');
      return;
    }

    if (d.mode === 'marquee') {
      ghost(null);
      if (!d.moved) { Store.select(null); return; }
      const [mx, my, mw, mh] = d.rect;
      const floor = Store.floor();
      const hits = [];
      for (const item of floor.items || []) {
        if (item.at[0] >= mx && item.at[0] <= mx + mw && item.at[1] >= my && item.at[1] <= my + mh) hits.push({ kind: 'item', id: item.id });
      }
      /* A room counts only if the marquee FULLY encloses it — "touches the
       * edge" would make a small box drawn anywhere near a big room's wall
       * select the whole room, which reads as the marquee doing something
       * unrelated to what was dragged over. Items have no size to be
       * ambiguous about, so they only need the point test above. */
      for (const room of floor.rooms || []) {
        const [bx, by, bw, bh] = PlanScene.roomBBox(room);
        if (bx >= mx && by >= my && bx + bw <= mx + mw && by + bh <= my + mh) hits.push({ kind: 'room', id: room.id });
      }
      Store.setMulti(d.shift ? S.multi.concat(hits) : hits);
    }
  }

  /* BDH: finishing an outline. Upstream only finished on a double-click
   * (whose two presses first added two more corners on top of each other),
   * Enter or a right-click, and "tap the first corner again" just added a
   * corner there, so on a tablet an outline could never be closed.
   *
   *   - a press within 24 px of the first corner (a 48 px target) closes
   *     it, once there are three corners; the cursor snaps to that corner
   *     and it lights up when the pointer is over it;
   *   - a second press on the last corner within 500 ms (a double-click or
   *     double-tap) finishes; a lone press there adds nothing;
   *   - Enter and the coach bar's Finish button finish, Backspace takes
   *     back the last corner, Esc and Cancel drop the outline;
   *   - fewer than three corners never finish (and never vanish either).
   * Leaving the tool, the floor or the project drops the outline. */
  const POLY_HIT_PX = HIT_PX / 2;
  /* A double press counts only on the same last corner (a few px of
   * jitter), not on a new corner placed near it. */
  const POLY_SAME_PX = 6;
  let polyCursor = null, polyLastAt = -1e9, polyProblem = null;

  /* Whether a new room with these corners would save, in words, or null.
   * The outline goes through the adapter's own conversion (corners within
   * 2 in merged, rounded to the inch, walls split where they meet other
   * rooms) and the server's outline rule (schema._polygon_ok) on the
   * result, so the editor can't accept what the save would refuse. */
  const OUTLINE_WORDS = {
    duplicate: 'Two corners are in the same place, or too close together to keep apart. Take one back with Backspace.',
    area: 'The corners are all in a line. Add a corner off the line.',
    cross: 'The outline crosses itself. Take corners back with Backspace and go round the room in order.',
    other: 'This outline would cut into the room next to it. Take corners back with Backspace and keep to its walls.',
  };
  function outlineProblem(room) {
    // Its own corners first, for the plainest reason (three in a line also
    // reuse a wall once converted, which would read as "crosses itself").
    const own = BDHAdapter.loopProblem(room.points.map((q) => [Math.round(q[0] * 12), Math.round(q[1] * 12)]));
    if (own) return OUTLINE_WORDS[own];
    if (!window.API || !API.state || !API.state.doc) return null;
    const fl = Store.floor();
    const trial = JSON.parse(JSON.stringify(S.project));
    const tf = trial.floors.find((f) => f.id === fl.id);
    if (!tf) return null;
    tf.rooms = (tf.rooms || []).concat([room]);
    const res = BDHAdapter.checkRoom(trial, API.state.doc, fl.id, room.id);
    if (!res) return null;
    // A problem the plan already had isn't this outline's doing.
    if (BDHAdapter.checkRoom(S.project, API.state.doc, fl.id, room.id)) return null;
    if (res.message) return res.message.replace(/^"[^"]*" is too small to save\.$/, OUTLINE_WORDS.duplicate);
    return res.mine ? OUTLINE_WORDS[res.kind] : OUTLINE_WORDS.other;
  }
  function polyPx(ev, p) {
    const r = svg.getBoundingClientRect(), z = S.view.zoom || 1, P = projector();
    return Math.hypot(r.left + P.X(p[0]) * z - ev.clientX, r.top + P.Y(p[1]) * z - ev.clientY);
  }
  const polyCanClose = () => !!polyPts && polyPts.length >= 3;
  function polyCursorAt(ev) {
    const ft = feetAt(ev);
    polyCursor = polyCanClose() && polyPx(ev, polyPts[0]) <= POLY_HIT_PX
      ? { x: polyPts[0][0], y: polyPts[0][1], hot: true } : { x: ft.x, y: ft.y, hot: false };
    return polyCursor;
  }
  function polyChanged() {
    try { window.dispatchEvent(new CustomEvent('fps:poly', { detail: { points: polyPts ? polyPts.length : 0 } })); } catch (e) { /* no window events */ }
  }
  function polyPress(ev, ft) {
    if (!polyPts) polyPts = [];
    const n = polyPts.length;
    if (polyCanClose() && polyPx(ev, polyPts[0]) <= POLY_HIT_PX) { finishPoly(); return; }
    if (n && polyPx(ev, polyPts[n - 1]) <= POLY_SAME_PX) {
      if (n >= 3 && ev.timeStamp - polyLastAt < 500) { finishPoly(); return; }
      polyLastAt = ev.timeStamp;
      return;
    }
    // A press that snaps onto the last corner adds nothing either.
    if (n && polyPts[n - 1][0] === ft.x && polyPts[n - 1][1] === ft.y) { polyLastAt = ev.timeStamp; return; }
    polyPts.push([ft.x, ft.y]);
    polyLastAt = ev.timeStamp;
    polyProblem = null;
    polyCursor = { x: ft.x, y: ft.y, hot: false };
    drawPolyGhost(polyCursor);
    polyChanged();
  }
  function popPolyPoint() {
    if (!polyPts || !polyPts.length) return false;
    polyPts.pop();
    polyProblem = null;
    if (!polyPts.length) { polyPts = null; ghost(null); }
    else drawPolyGhost(polyCursor);
    polyChanged();
    return true;
  }

  function drawPolyGhost(cursor) {
    if (!polyPts || !polyPts.length || !scene) return;
    const P = scene.projector, z = S.view.zoom || 1;
    const pts = polyPts.concat(cursor && !cursor.hot ? [[cursor.x, cursor.y]] : []);
    const d = pts.map((p, i) => `${i ? 'L' : 'M'} ${P.X(p[0])} ${P.Y(p[1])}`).join(' ') + (pts.length > 2 || (cursor && cursor.hot) ? ' Z' : '');
    const g = el('g', { 'pointer-events': 'none', 'data-poly-ghost': polyPts.length });
    g.appendChild(el('path', { d, class: 'ghost' }));
    const hot = !!(cursor && cursor.hot);
    /* Touch has no hover to light the first corner up, so once the outline
     * can close its 48 px target shows all the time there. */
    const ring = hot || (polyCanClose() && touching());
    polyPts.forEach((p, i) => {
      const x = P.X(p[0]), y = P.Y(p[1]);
      if (i === 0) {
        if (ring) g.appendChild(el('circle', { cx: x, cy: y, r: POLY_HIT_PX / z, class: 'poly-close-ring' }));
        g.appendChild(el('circle', { cx: x, cy: y, r: (hot ? 9 : 7) / z,
          class: 'handle poly-first' + (hot ? ' hot' : ''), 'data-poly-first': hot ? 'hot' : '' }));
      } else g.appendChild(el('circle', { cx: x, cy: y, r: 4 / z, class: 'handle poly-pt' }));
    });
    ghost(g);
  }

  function finishPoly() {
    if (!polyPts) return false;
    if (polyPts.length < 3) { toast('A room needs at least three corners.', true); return false; }
    /* BDH: an outline the server would refuse stays open to fix, with the
     * reason, before anything reaches the store or the undo stack. */
    const name = `Room ${(Store.floor().rooms || []).length + 1}`;
    const id = Store.newRoomId(name);
    const pts = polyPts.map((p) => [round4(p[0]), round4(p[1])]);
    const room = {
      id, name, _autoId: true, shape: 'poly', rect: null, points: pts,
      floor: 'default', outdoor: false, noLabel: false,
      chip_at: null, chip_rotate: 0, part_of: null,
    };
    const problem = outlineProblem(room);
    if (problem) { polyProblem = problem; toast(problem, true); polyChanged(); return false; }
    polyProblem = null;
    polyPts = null;
    polyCursor = null;
    ghost(null);
    polyChanged();
    Store.mutate(() => { Store.floor().rooms.push(room); }, 'draw shape');
    Store.select('room', id);
    Store.setTool('select');
    return true;
  }

  function cancelPoly() {
    const had = !!polyPts;
    polyPts = null; polyCursor = null; polyProblem = null;
    if (had) { ghost(null); drawSelection(); polyChanged(); }
  }

  /* The one place an item is actually created from a library type — shared by
   * the click-to-place tool below and by dropping a library button straight
   * onto the plan, so the two ways in cannot drift into placing a subtly
   * different object. */
  function placeType(typeKey, ft) {
    const t = S.library.types[typeKey];
    if (!t) return null;
    const floor = Store.floor();
    const kind = t.kind;
    const type = typeKey.includes('.') ? typeKey.split('.').slice(1).join('.') : typeKey;
    const id = Store.newItemId(kind);
    const room = PlanScene.roomAt(floor, ft.x, ft.y);
    /* Defaults can contain arrays (value-label thresholds are the first stock
     * example). A shallow copy would make editing one placed label mutate the
     * library default and every later label in the session. */
    const props = Store.clone(t.defaults || {});
    /* BDH: furniture lands centred on the tap, and a device placed from the
     * Home Assistant list arrives already linked (bdh-editor.js). */
    let at = [round4(ft.x), round4(ft.y)];
    if (kind === 'furniture' && props.w && props.h) at = [round4(ft.x - props.w / 2), round4(ft.y - props.h / 2)];
    const extra = kind !== 'furniture' && window.BDHEditor && BDHEditor.placing
      ? BDHEditor.placing(typeKey, room, floor, ft) : null;
    if (extra === false) return null;
    const item = { id, kind, type, at, room: room ? room.id : null,
      entity: kind === 'furniture' ? undefined : null, name: null, props };
    if (extra) {
      item.entity = extra.entity || null;
      item.name = extra.name || null;
      item.props = Object.assign(props, { bdh: extra.bdh });
    }
    Store.mutate(() => { floor.items.push(item); }, 'place ' + type);
    Store.select('item', id);
    return id;
  }

  function placeArmed(ft) {
    placeType(S.armed.typeKey, ft);
    // Stay armed: placing eight spots in a row should not need eight trips to
    // the palette. Escape or the Select tool disarms.
  }

  function placeAperture(hit) {
    const floor = Store.floor();
    const e = hit.edge;
    /* The chosen type's own dimensions, not a fixed 2.5 ft: a double door and a
     * ventilator are not the same size, and starting every opening at the same
     * width means every one of them needs fixing by hand afterwards. */
    const typeKey = S.openingType || 'door';
    const def = ((S.boundaries && S.boundaries.openingTypes) || {})[typeKey] || {};
    const dp = def.props || {};
    const w = dp.w || 2.5;
    /* BDH: an angled wall measures from its start, like PlanScene.pointOn. */
    const len = Math.hypot(e.b[0] - e.a[0], e.b[1] - e.a[1]);
    const along = e.diagonal ? Math.hypot(hit.at[0] - e.a[0], hit.at[1] - e.a[1]) : e.horizontal ? hit.at[0] : hit.at[1];
    const lo = e.diagonal ? 0 : e.horizontal ? Math.min(e.a[0], e.b[0]) : Math.min(e.a[1], e.b[1]);
    const hi = e.diagonal ? len : e.horizontal ? Math.max(e.a[0], e.b[0]) : Math.max(e.a[1], e.b[1]);
    if (hi - lo < w) { toast(`That wall is ${(hi - lo).toFixed(1)}′ — too short for a ${def.label || typeKey}.`, true); return; }
    const at = Math.max(lo, Math.min(hi - w, Store.snap(along - w / 2)));
    ghost(null);
    let id = 'op1';
    const taken = new Set((floor.openings || []).map((o) => o.id));
    for (let i = 1; taken.has('op' + i); i++) id = 'op' + (i + 1);
    Store.mutate(() => {
      floor.openings = floor.openings || [];
      /* BDH: the edge index as well as the letter. An L-shaped room has two
       * walls facing each way, and the letter alone put a door on the long
       * wall onto the short one, which blocked every save (issue #30). */
      const op = { id, type: typeKey, room: hit.room.id, wall: e.wall, edge: e.index, at: round4(at), w };
      for (const k of ['h', 'sill', 'swing', 'hinge', 'leaves', 'leafRatio', 'slideTo', 'trackFt', 'depth', 'curtain']) {
        if (dp[k] !== undefined) op[k] = dp[k];
      }
      /* BDH: stairs are an opening with a BDH kind of their own. */
      if (window.BDHEditor && BDHEditor.apertureBdh) {
        const b = BDHEditor.apertureBdh(typeKey);
        if (b) op.bdh = b;
      }
      floor.openings.push(op);
    }, 'place ' + (def.label || 'opening'));
    Store.select('opening', id);
  }

  const round4 = (n) => Math.round(n * 10000) / 10000;

  /* A room's bounds come from its real footprint. A furniture item's `at` IS
   * its top-left corner (plan-scene.js draws it that way), so it has a real
   * left edge distinct from its right one; a device/fixture's `at` is a
   * CENTRE with no footprint at all, so all four edges and both centres
   * collapse to the same point — "align left" and "align right" on a bare
   * device do the same thing, which is the only honest answer for something
   * with no width to have a left or right side OF. */
  function memberBounds(m, floor) {
    if (m.kind === 'item') {
      const item = floor.items.find((i) => i.id === m.id);
      if (!item) return null;
      const t = PlanScene.resolveType(S.library, item) || {};
      if ((item.kind || t.kind) === 'furniture') {
        const w = (item.props && item.props.w) || 3, h = (item.props && item.props.h) || 3;
        return { x0: item.at[0], y0: item.at[1], x1: item.at[0] + w, y1: item.at[1] + h };
      }
      return { x0: item.at[0], y0: item.at[1], x1: item.at[0], y1: item.at[1] };
    }
    const room = floor.rooms.find((r) => r.id === m.id);
    if (!room) return null;
    const [bx, by, bw, bh] = PlanScene.roomBBox(room);
    return { x0: bx, y0: by, x1: bx + bw, y1: by + bh };
  }

  /* BDH: a door or window on a straight wall keeps `at` in plan feet along
   * that wall's axis (FPS's convention), so a room that moves must carry its
   * openings with it. Upstream left them where they were: they slid along
   * the wall or fell off its end, and the adapter then dropped them, shade
   * and all. An angled wall measures from its own start corner and needs
   * nothing. Snapshot before the move, then apply each delta to the
   * snapshot. */
  function openingsOf(floor, roomIds, skipItems) {
    const out = [];
    for (const op of floor.openings || []) {
      if (!roomIds.has(op.room) || typeof op.at !== 'number') continue;
      const room = (floor.rooms || []).find((r) => r.id === op.room);
      if (!room) continue;
      const edges = PlanScene.roomEdges(room);
      const e = (op.edge !== undefined && op.edge !== null) ? edges.find((x) => x.index === op.edge)
        : edges.find((x) => x.wall === op.wall && !x.diagonal);
      if (!e || e.diagonal) continue;
      out.push({ op, axis: e.horizontal ? 0 : 1, at: op.at });
    }
    /* BDH: and its contents. A pin or a piece of furniture whose centre is
     * inside a moving room rides with it, keeping its offset; anything
     * outside stays put. Items that are themselves part of a group move are
     * moved by the group, not twice. */
    const rooms = (floor.rooms || []).filter((r) => roomIds.has(r.id));
    for (const it of floor.items || []) {
      if (!Array.isArray(it.at) || (skipItems && skipItems.has(it.id))) continue;
      const p = it.props || {};
      const c = it.kind === 'furniture' ? [it.at[0] + (Number(p.w) || 3) / 2, it.at[1] + (Number(p.h) || 3) / 2] : it.at;
      if (rooms.some((r) => PlanScene.pointInRoom(r, c[0], c[1]))) out.push({ item: it, at: it.at.slice() });
    }
    return out;
  }
  function carryOpenings(list, dx, dy) {
    for (const o of list || []) {
      if (o.item) o.item.at = [round4(o.at[0] + dx), round4(o.at[1] + dy)];
      else o.op.at = round4(o.at + (o.axis ? dy : dx));
    }
  }
  /* For drag end: read, put back and re-apply what carryOpenings moved. */
  const riderAt = (o) => (o.item ? o.item.at.slice() : o.op.at);
  const setRider = (o, v) => { if (o.item) o.item.at = Array.isArray(v) ? v.slice() : v; else o.op.at = v; };

  /* BDH: a corner drag reshapes the walls under a room's doors and windows.
   * Each keeps its place in the house, measured along its wall; one that no
   * longer fits on its wall is slid back onto it. `placeOpenings` answers
   * null when a wall has got shorter than an opening on it, and the corner
   * drag stops short of that. Upstream left them where the numbers said and
   * the adapter dropped the ones that fell off. */
  function edgeFor(edges, op) {
    return (op.edge !== undefined && op.edge !== null) ? edges.find((x) => x.index === op.edge)
      : edges.find((x) => x.wall === op.wall && !x.diagonal);
  }
  function wallOpenings(floor, room) {
    const out = [], edges = PlanScene.roomEdges(room);
    for (const op of floor.openings || []) {
      if (op.room !== room.id || typeof op.at !== 'number') continue;
      const e = edgeFor(edges, op);
      if (!e) continue;
      const w = Number(op.w) || 2.5, mid = op.at + w / 2;
      let c;
      if (e.diagonal) {
        const len = Math.hypot(e.b[0] - e.a[0], e.b[1] - e.a[1]) || 1;
        c = [e.a[0] + (e.b[0] - e.a[0]) * mid / len, e.a[1] + (e.b[1] - e.a[1]) * mid / len];
      } else c = e.horizontal ? [mid, e.fixed] : [e.fixed, mid];
      /* BDH: and where it is measured from the wall's first end (the corner
       * the wall starts at in the room's outline), which is what keeps the
       * openings' order tied to the wall's ends however the wall turns. */
      out.push({ op, at: op.at, w, c, s: fromStart(e, c) });
    }
    return out;
  }
  /* The unit direction from a wall's first end to its second, and how far
   * along that a point lies from the first end. */
  function wallDir(e) {
    const dx = e.b[0] - e.a[0], dy = e.b[1] - e.a[1], len = Math.hypot(dx, dy) || 1;
    return [dx / len, dy / len];
  }
  function fromStart(e, c) {
    const u = wallDir(e);
    return (c[0] - e.a[0]) * u[0] + (c[1] - e.a[1]) * u[1];
  }
  /* The openings on one wall are placed together, as a block: each keeps
   * its place in the house, and if the block no longer fits between the
   * wall's ends it slides as a whole, keeping their order and the gaps
   * between them. Placed one by one they slid onto the same spot and
   * stacked. A wall shorter than its block answers null: the corner drag
   * stops there. */
  function placeOpenings(room, list, dry) {
    if (!list || !list.length) return true;
    const edges = PlanScene.roomEdges(room), walls = new Map();
    for (const o of list) {
      const e = edgeFor(edges, o.op);
      if (!e) return null;
      if (!walls.has(e.index)) walls.set(e.index, { e, list: [] });
      walls.get(e.index).list.push(o);
    }
    /* One reference point per wall is projected onto the wall as it is now;
     * every other opening keeps its distance from it along the wall.
     * Projected one by one onto a wall that had turned, the gaps shrank
     * with the angle's cosine and the openings ran into each other.
     * Distances run from the wall's first end, so the opening nearer that
     * corner stays nearer it however far the wall turns: a wall dragged
     * through vertical used to swap its openings when the turn crossed a
     * right angle. `at` is then read back the way the wall measures it:
     * from the first end on an angled wall, as x or y on a straight one. */
    for (const w of walls.values()) {
      const e = w.e, u = wallDir(e);
      const ref = w.list[0];
      const sRef = fromStart(e, ref.c);
      let atOf;
      if (e.diagonal) {
        w.lo = 0; w.hi = Math.hypot(e.b[0] - e.a[0], e.b[1] - e.a[1]) || 1;
        atOf = (s, wd) => s - wd / 2;
      } else {
        w.lo = e.lo; w.hi = e.hi;
        const k = e.horizontal ? 0 : 1;
        atOf = (s, wd) => e.a[k] + u[k] * s - wd / 2;
      }
      w.ops = w.list.map((o) => ({ o, t: atOf(sRef + (o.s - ref.s), o.w) }));
    }
    const next = new Map();
    for (const w of walls.values()) {
      const first = Math.min(...w.ops.map((x) => x.t));
      const last = Math.max(...w.ops.map((x) => x.t + x.o.w));
      if (w.hi - w.lo < last - first - 1e-6) return null;
      const shift = first < w.lo ? w.lo - first : last > w.hi ? w.hi - last : 0;
      for (const x of w.ops) next.set(x.o, round4(x.t + shift));
    }
    if (!dry) for (const o of list) o.op.at = next.get(o);
    return true;
  }
  /* BDH: rider ownership is settled before anything moves. Align moves its
   * rooms one at a time, and a pin carried into a room that had not moved
   * yet was carried a second time by it. Each rider belongs to the first
   * moving room it is in, and moves once, with that room. */
  function ridersByRoom(floor, roomIds, skipItems) {
    const out = new Map();
    const rooms = (floor.rooms || []).filter((r) => roomIds.has(r.id));
    for (const o of openingsOf(floor, roomIds, skipItems)) {
      let owner = o.op ? o.op.room : null;
      if (o.item) {
        const p = o.item.props || {};
        const c = o.item.kind === 'furniture' ? [o.at[0] + (Number(p.w) || 3) / 2, o.at[1] + (Number(p.h) || 3) / 2] : o.at;
        const r = rooms.find((x) => PlanScene.pointInRoom(x, c[0], c[1]));
        owner = r && r.id;
      }
      if (!out.has(owner)) out.set(owner, []);
      out.get(owner).push(o);
    }
    return out;
  }
  function translateMember(m, floor, dx, dy, riders) {
    if (m.kind === 'item') {
      const item = floor.items.find((i) => i.id === m.id);
      if (item) item.at = [round4(item.at[0] + dx), round4(item.at[1] + dy)];
    } else {
      const room = floor.rooms.find((r) => r.id === m.id);
      if (!room) return;
      carryOpenings(riders || openingsOf(floor, new Set([room.id]), new Set((S.multi || []).filter((x) => x.kind === 'item').map((x) => x.id))), dx, dy);
      if (room.shape === 'poly' && room.points) room.points = room.points.map((p) => [round4(p[0] + dx), round4(p[1] + dy)]);
      else if (room.rect) room.rect = [round4(room.rect[0] + dx), round4(room.rect[1] + dy), room.rect[2], room.rect[3]];
    }
  }

  /* mode: left/centerX/right/top/centerY/bottom. Explicit buttons for exactly
   * what the drag-time guides above do implicitly — "line these up" without
   * having to drag any one of them precisely enough to trip a guide. Each
   * member moves by a plain translation (never a resize), so a fan and a
   * room can align edges without either one changing size to do it. */
  function alignMulti(mode) {
    if (S.multi.length < 2) return;
    const floor = Store.floor();
    const bounds = S.multi.map((m) => ({ m, b: memberBounds(m, floor) })).filter((x) => x.b);
    if (bounds.length < 2) return;
    const axisX = mode === 'left' || mode === 'right' || mode === 'centerX';
    let ref;
    if (mode === 'left') ref = Math.min(...bounds.map((x) => x.b.x0));
    else if (mode === 'right') ref = Math.max(...bounds.map((x) => x.b.x1));
    else if (mode === 'centerX') ref = bounds.reduce((s, x) => s + (x.b.x0 + x.b.x1) / 2, 0) / bounds.length;
    else if (mode === 'top') ref = Math.min(...bounds.map((x) => x.b.y0));
    else if (mode === 'bottom') ref = Math.max(...bounds.map((x) => x.b.y1));
    else if (mode === 'centerY') ref = bounds.reduce((s, x) => s + (x.b.y0 + x.b.y1) / 2, 0) / bounds.length;
    else return;
    const owned = ridersByRoom(floor, new Set(bounds.filter((x) => x.m.kind === 'room').map((x) => x.m.id)),
      new Set(bounds.filter((x) => x.m.kind === 'item').map((x) => x.m.id)));
    Store.mutate(() => {
      for (const { m, b } of bounds) {
        const cur = axisX
          ? (mode === 'left' ? b.x0 : mode === 'right' ? b.x1 : (b.x0 + b.x1) / 2)
          : (mode === 'top' ? b.y0 : mode === 'bottom' ? b.y1 : (b.y0 + b.y1) / 2);
        translateMember(m, floor, axisX ? ref - cur : 0, axisX ? 0 : ref - cur, m.kind === 'room' ? (owned.get(m.id) || []) : null);
      }
    }, 'align');
  }

  function deleteSelected(options = {}) {
    /* BDH: never while an outline is being drawn (its keys are its own). */
    if (S.tool === 'poly') return;
    if (S.selection?.kind === 'annotation') { NotesUI.remove(S.selection.id); return; }
    const attached = options.withNotes ? new Set((Store.floor()?.annotations || [])
      .filter(n => Annotations.anchor(Store.floor(), n.target, S.library)).map(n => n.id)) : null;
    const pruneNotes = floor => {
      if (attached) floor.annotations = (floor.annotations || []).filter(n => !attached.has(n.id) || Annotations.anchor(floor, n.target, S.library));
    };
    const label = selectedLabel();
    if (label) { Store.mutate(() => { label.noLabel = true; }, 'hide room label'); Store.select('room', label.id); return; }
    if (S.multi.length > 1) {
      const roomIds = new Set(S.multi.filter((m) => m.kind === 'room').map((m) => m.id));
      const itemIds = new Set(S.multi.filter((m) => m.kind === 'item').map((m) => m.id));
      if (!roomIds.size && !itemIds.size) return;
      const floor = Store.floor();
      Store.mutate(() => {
        floor.rooms = floor.rooms.filter((r) => !roomIds.has(r.id));
        floor.items = (floor.items || []).filter((i) => !itemIds.has(i.id));
        floor.openings = (floor.openings || []).filter((o) => !roomIds.has(o.room));
        floor.boundaries = (floor.boundaries || []).filter((b) => !roomIds.has(b.room));
        pruneNotes(floor);
      }, 'delete selection');
      Store.select(null);
      return;
    }
    const sel = Store.selected();
    if (!sel) return;
    const floor = Store.floor();
    const kind = S.selection.kind;
    Store.mutate(() => {
      if (kind === 'room') {
        floor.rooms = floor.rooms.filter((r) => r.id !== sel.id);
        floor.openings = (floor.openings || []).filter((a) => a.room !== sel.id);
        floor.boundaries = (floor.boundaries || []).filter((b) => b.room !== sel.id);
      } else if (kind === 'opening') {
        floor.openings = (floor.openings || []).filter((o) => o.id !== sel.id);
      } else {
        floor.items = floor.items.filter((i) => i.id !== sel.id);
      }
      pruneNotes(floor);
    }, 'delete');
    Store.select(null);
  }

  /* Zoom, optionally about a point on the screen.
   *
   * Without an anchor the plan is centred in its scroller, so zooming in walks
   * away from whatever you were looking at and you go hunting for it with the
   * scrollbars — the single most irritating thing about the editor at any zoom
   * above Fit. With one, the point under the pointer (or between two fingers)
   * is still under it afterwards, which is what every map and every design
   * tool does and what nobody notices until it is missing.
   *
   * The correction is measured, not calculated: where that fraction of the
   * drawing ACTUALLY landed after the resize, minus where it should be. That
   * survives the plan being centred when it is small, clamped when it is
   * large, and every rounding in between. */
  function zoomTo(z, anchor, light, fitting) {
    fitted = false;
    const next = Math.max(fitting ? FIT_MIN : 0.2, Math.min(6, z));
    if (!scene) { S.view.zoom = next; return; }
    /* BDH: with no anchor, zoom about the middle of the pane. The plan used
     * to sit centred in a scroller bigger than itself; on the board (whose
     * margin follows the zoom) an unanchored zoom left the scroll where it
     * was and the drawing somewhere off the pane. Fit centres afterwards. */
    if (!anchor && !fitting) {
      const r = wrap.getBoundingClientRect();
      anchor = { x: r.left + wrap.clientWidth / 2, y: r.top + wrap.clientHeight / 2 };
    }
    const box = anchor ? svg.getBoundingClientRect() : null;
    /* BDH: the anchor is held in plan feet. The board's margin follows the
     * zoom (boardFt), so a repaint can move the frame; the fraction of the
     * old box no longer names the same point of the plan. */
    const P0 = scene.projector, z0 = S.view.zoom || 1;
    const fAt = box && box.width ? { x: P0.invX((anchor.x - box.left) / z0), y: P0.invY((anchor.y - box.top) / z0) } : null;

    S.view.zoom = next;
    if (light) {
      svg.setAttribute('width', scene.width * next);
      svg.setAttribute('height', scene.height * next);
    } else paint();

    if (anchor && fAt) {
      const after = svg.getBoundingClientRect(), P = scene.projector;
      wrap.scrollLeft += (after.left + P.X(fAt.x) * next) - anchor.x;
      wrap.scrollTop += (after.top + P.Y(fAt.y) * next) - anchor.y;
    }
    Store.emit('view');
  }

  /* The status bar's − and + buttons, and the keyboard's. They zoom about the
   * middle of what you are looking at rather than about the middle of the
   * drawing, for the same reason the wheel zooms about the pointer: the thing
   * you were looking at is the thing you want to still be looking at. */
  function zoomStep(mul) {
    const r = wrap.getBoundingClientRect();
    zoomTo(S.view.zoom * mul, { x: r.left + r.width / 2, y: r.top + r.height / 2 });
  }

  /* Fit is a MODE, not a one-off. It used to run once at boot, so anything
   * that changed the room the plan has afterwards — the window resized, the
   * shortcut bar shown, the top bar or status bar wrapping to another row,
   * a tablet turned — left the plan at a zoom chosen for a pane that no longer
   * existed, and on a narrow window it opened at a third of what fits. Until
   * somebody zooms by hand (every other route into zoomTo clears `fitted`),
   * the plan keeps fitting whatever space it is given.
   *
   * The margin is the scroller's own padding, read rather than assumed — a
   * hard-coded 44 px on top of 18 px of padding each side was most of why a
   * fitted plan looked small — plus 2 px, so that rounding can never summon
   * the scrollbars whose arrival would shrink the pane and fit again. */
  let fitted = false, fitWatch = null, fitSettle = 0;
  /* BDH: Fit frames what is drawn, not the open-ended drawing area around
   * it (the area always runs 30 ft past the last wall). An empty floor
   * frames a house-sized patch at the grid's origin, where the first room
   * goes: the board has a pane-sized margin all round (boardFt), and
   * fitting the whole board without centring it left a new plan scrolled
   * to its top-left margin with the grid off in the bottom right. */
  const EMPTY_FT = [40, 30];
  /* BDH: Fit goes as far out as the uncovered strip needs; a floor under it
   * clipped a big plan behind the panels. The buttons keep their 20 %. */
  const FIT_MAX = 2, FIT_MIN = 0.0005, MIN_SIDE = 0.5;
  function contentFt() {
    const floor = Store.floor();
    if (!floor) return null;
    const xs = [], ys = [];
    for (const r of floor.rooms || []) {
      const pts = r.shape === 'poly' && Array.isArray(r.points) ? r.points
        : (r.rect ? [[r.rect[0], r.rect[1]], [r.rect[0] + r.rect[2], r.rect[1] + r.rect[3]]] : []);
      for (const p of pts) { xs.push(p[0]); ys.push(p[1]); }
    }
    for (const it of floor.items || []) if (it.at) {
      xs.push(it.at[0]); ys.push(it.at[1]);
      const p = it.props || {};
      if (it.kind === 'furniture' && p.w && p.h) { xs.push(it.at[0] + p.w); ys.push(it.at[1] + p.h); }
    }
    const fb = floor.bdh || {};
    if (Array.isArray(fb.wall_screen)) { xs.push(fb.wall_screen[0]); ys.push(fb.wall_screen[1]); }
    const bg = fb.background;
    if (bg && bg.w && bg.h) {
      /* BDH: the photo's corners as drawn, turned about its centre: the
       * unturned rectangle clipped a long photo turned 90°. */
      const cx = bg.x + bg.w / 2, cy = bg.y + bg.h / 2;
      const rad = (Number(bg.rotation) || 0) * Math.PI / 180, co = Math.cos(rad), si = Math.sin(rad);
      for (const [px, py] of [[bg.x, bg.y], [bg.x + bg.w, bg.y], [bg.x + bg.w, bg.y + bg.h], [bg.x, bg.y + bg.h]]) {
        xs.push(cx + (px - cx) * co - (py - cy) * si);
        ys.push(cy + (px - cx) * si + (py - cy) * co);
      }
    }
    const ok = (v) => Number.isFinite(v);
    const fx = xs.filter(ok), fy = ys.filter(ok);
    if (!fx.length || !fy.length) return [0, 0, EMPTY_FT[0], EMPTY_FT[1]];
    return [Math.min(...fx), Math.min(...fy), Math.max(...fx), Math.max(...fy)];
  }
  function drawingBox() {
    if (!scene) return null;
    const c = contentFt();
    if (!c) return null;
    const P = scene.projector;
    return { x: P.X(c[0]), y: P.Y(c[1]), w: Math.max(P.S(4), P.X(c[2]) - P.X(c[0])),
      h: Math.max(P.S(4), P.Y(c[3]) - P.Y(c[1])) };
  }
  /* BDH: the part of the pane nothing covers. On a tablet (1300 px and
   * narrower) the palette and the inspector float over the canvas instead of
   * taking their own column, so fitting to the whole pane put the drawing
   * half under them. Fit never falls back to the covered pane: a strip only
   * a few dozen pixels wide still gets the whole drawing, small. */
  function visibleRect() {
    const wr = wrap.getBoundingClientRect();
    let left = wr.left, right = wr.right;
    for (const el of document.querySelectorAll('.xpal, .xinsp')) {
      const cs = getComputedStyle(el);
      if (cs.display === 'none' || cs.position !== 'absolute') continue;
      const r = el.getBoundingClientRect();
      if (!r.width || r.bottom <= wr.top || r.top >= wr.bottom || r.right <= left || r.left >= right) continue;
      if (r.left - wr.left <= wr.right - r.right) left = Math.max(left, r.right);
      else right = Math.min(right, r.left);
    }
    if (right - left < 1) { left = wr.left; right = wr.left + 1; }
    return { left, right, top: wr.top, bottom: wr.top + wrap.clientHeight, width: right - left, height: wrap.clientHeight };
  }
  function fitZoom() {
    const cs = getComputedStyle(wrap);
    const v = visibleRect();
    const w = Math.min(v.width, wrap.clientWidth) - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight) - 2;
    const h = wrap.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom) - 2;
    const b = drawingBox();
    /* BDH: a narrow strip between the drawers still gets the whole drawing,
     * small: the margin shrinks with it rather than going negative. */
    const m = Math.min(64, Math.max(0, w) / 4, Math.max(0, h) / 4);
    if (b) return Math.max(FIT_MIN, Math.min(FIT_MAX, (w - m) / (b.w + 60), (h - m) / (b.h + 60)));
    return Math.max(FIT_MIN, Math.min(w / scene.width, h / scene.height));
  }
  /* BDH: the board's margin follows the zoom, so after a cheap resize (only
   * the SVG's box rescaled, the board not rebuilt) the margin can be too
   * small to scroll the drawing to the middle of a narrow strip. If the
   * scroll couldn't get there, rebuild the board and centre again. */
  function centreDrawing() {
    const off = () => {
      const b = drawingBox();
      if (!b) return null;
      const z = S.view.zoom;
      const r = svg.getBoundingClientRect(), v = visibleRect();
      return [r.left + (b.x + b.w / 2) * z - (v.left + v.width / 2),
              r.top + (b.y + b.h / 2) * z - (v.top + v.height / 2)];
    };
    for (let i = 0; i < 2; i++) {
      const d = off();
      if (!d) return;
      wrap.scrollLeft += d[0];
      wrap.scrollTop += d[1];
      const e = off();
      if (!e || (Math.abs(e[0]) <= 1 && Math.abs(e[1]) <= 1) || i) return;
      paint();
    }
  }
  /* While the view is fitted, a palette or inspector sliding over the
   * canvas changes the space the plan has, just as a docked one resizing
   * the pane does (the ResizeObserver below), so fit again. */
  let overlayWatch = null, overlaySig = '';
  function watchOverlays() {
    if (overlayWatch || !window.MutationObserver) return;
    const sig = () => { const v = visibleRect(); return v.left + ',' + v.right; };
    overlaySig = sig();
    overlayWatch = new MutationObserver(() => {
      const s = sig();
      if (s === overlaySig) return;
      overlaySig = s;
      if (fitted && scene) { zoomTo(fitZoom(), null, true, true); centreDrawing(); fitted = true; paint(); }
    });
    overlayWatch.observe(document.body, { attributes: true, attributeFilter: ['class'] });
  }
  function fit() {
    if (!scene) return;
    zoomTo(fitZoom(), null, false, true);
    centreDrawing();
    fitted = true;
    watchOverlays();
    if (!fitWatch && window.ResizeObserver) {
      /* While the pane is being dragged to a new size only the SVG's box
       * changes (the same cheap path a pinch takes), and the full repaint —
       * handles are sized in screen pixels, so they do depend on zoom — waits
       * until the resizing stops. A cheap wall tablet should not rebuild the
       * whole plan sixty times for one rotation. */
      fitWatch = new ResizeObserver(() => {
        if (!fitted || !scene) return;
        zoomTo(fitZoom(), null, true, true);
        centreDrawing();
        fitted = true;
        clearTimeout(fitSettle);
        fitSettle = setTimeout(() => { if (fitted) paint(); }, 150);
      });
      fitWatch.observe(wrap);
    }
  }
  /* A different floor is a different drawing: if the plan was fitted, fit the
   * new one too. A zoom somebody chose is left alone.
   * BDH: always fit. A zoom and scroll chosen for one floor point at nothing
   * useful on another, and an empty floor has to open on its grid. */
  function refit() { fit(); }

  function toast(msg, isErr) { if (window.Panels) Panels.toast(msg, isErr); }

  function init(opts) {
    svg = document.getElementById('canvas');
    wrap = document.getElementById('canvasScroll');
    /* Scrolled far enough that the light canvas no longer covers what is on
     * screen: drawn again once the scrolling stops. */
    let scrollTimer = 0;
    wrap.addEventListener('scroll', () => {
      clearTimeout(scrollTimer);
      scrollTimer = setTimeout(() => paintLight(), 150);
    }, { passive: true });
    onStatus = opts.onStatus || onStatus;
    onInspect = opts.onInspect || onInspect;

    /* The starting guess, corrected by the first real event. A tablet should
     * not have to be touched once before its handles are the right size. */
    try {
      if (window.matchMedia && window.matchMedia('(pointer: coarse)').matches) pointerKind = 'touch';
    } catch (e) { /* an engine without matchMedia keeps the mouse defaults */ }

    /* A press or a release acts on what is on screen: draw a frame still
     * pending first (see requestPaint). */
    const current = (fn) => (ev) => { flushPaint(); return fn(ev); };
    svg.addEventListener('pointerdown', current(begin));
    svg.addEventListener('pointermove', move);
    svg.addEventListener('pointerup', current(end));
    svg.addEventListener('pointercancel', current(end));
    svg.addEventListener('pointerleave', () => { const g = svg.querySelector('#fps-measure'); if (g) g.replaceChildren(); });
    svg.addEventListener('dblclick', current((ev) => { if (S.tool === 'poly') { ev.preventDefault(); finishPoly(); } }));
    svg.addEventListener('contextmenu', current((ev) => { ev.preventDefault(); cancelHold(); if (S.tool === 'poly') finishPoly(); else if (!contextHeld) contextAt(ev); }));
    /* BDH: capture lost while the drag's own pointer is still down (the
     * normal pointerup has already ended the drag by the time its implicit
     * release arrives) ends the drag through settle(). */
    svg.addEventListener('lostpointercapture', (ev) => {
      cancelHold();
      if (drag && pointers.size === 1 && pointers.has(ev.pointerId)) { pointers.delete(ev.pointerId); settle(); }
    });
    window.addEventListener('blur', cancelHold);
    Store.on(onStoreChange);
    /* BDH: and before any edit, undo, redo or new project is snapshotted. */
    if (Store.beforeChange) Store.beforeChange(settleBeforeChange);
    if (Store.afterChange) Store.afterChange(() => released());
    svg.addEventListener('keydown', ev => { if (ev.target.dataset.annotation && ['Enter',' '].includes(ev.key)) { ev.preventDefault(); ev.stopPropagation(); NotesUI.edit(ev.target.dataset.annotation); } });

    /* Hold Space to pan — promised by the Pan tool's own tooltip since the
     * first version of this editor, and bound by nothing until now. It is the
     * gesture a trackpad most wants: two-finger scroll moves the pane, but
     * grabbing the paper is what you reach for when the other hand is already
     * on the keyboard. */
    const typingNow = () => /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement?.tagName || '');
    window.addEventListener('keydown', (ev) => {
      if (ev.code !== 'Space' || ev.repeat || typingNow()) return;
      /* BDH: in Preview, Space presses the focused guest-view button. */
      if (window.BDHShell && BDHShell.previewing && BDHShell.previewing()) return;
      ev.preventDefault();
      spaceHeld = true;
      svg.classList.add('space-pan');
    });
    const dropSpace = () => { spaceHeld = false; svg.classList.remove('space-pan'); };
    window.addEventListener('keyup', (ev) => { if (ev.code === 'Space') dropSpace(); });
    /* Alt-tabbing away with Space down otherwise leaves the canvas convinced
     * it is still held, and every click pans. */
    window.addEventListener('blur', dropSpace);

    /* One wheel, three devices.
     *
     *   mouse       a notch is ±100px and Ctrl means zoom
     *   trackpad    a pinch arrives as ctrlKey with a small delta — the
     *               browser's own convention, not ours — and a two-finger
     *               scroll arrives as a plain wheel, which keeps scrolling
     *               the pane
     *   Mac         Cmd is the modifier people reach for, so honour both
     *
     * Exponential rather than a fixed step per event, so the tiny deltas a
     * trackpad pinch emits accumulate smoothly instead of snapping a notch at
     * a time, and one wheel notch still lands near the 1.12 it always was. */
    wrap.addEventListener('wheel', (ev) => {
      if (!ev.ctrlKey && !ev.metaKey) return;   // plain wheel keeps scrolling the pane
      flushPaint();
      ev.preventDefault();
      const px = ev.deltaMode === 1 ? ev.deltaY * 16
        : ev.deltaMode === 2 ? ev.deltaY * wrap.clientHeight : ev.deltaY;
      const factor = Math.min(2, Math.max(0.5, Math.exp(-px * 0.0015)));
      zoomTo(S.view.zoom * factor, { x: ev.clientX, y: ev.clientY });
    }, { passive: false });

    /* Drag a library button straight onto the plan. Native HTML drag and
     * drop, not a pointer-tracked ghost: it's the gesture every user already
     * has for "take this from over there and put it there", and the browser
     * gives the drag image and the drop-allowed cursor for free. `dragover`
     * only sees the MIME type (browsers withhold the payload until `drop`,
     * for cross-site drags), which is exactly enough to say yes and light up
     * the canvas. */
    svg.addEventListener('dragover', (ev) => {
      if (!ev.dataTransfer.types.includes(FPS_DND_TYPE)) return;
      ev.preventDefault();
      ev.dataTransfer.dropEffect = 'copy';
      wrap.classList.add('drop-target');
    });
    svg.addEventListener('dragleave', () => wrap.classList.remove('drop-target'));
    svg.addEventListener('drop', (ev) => {
      flushPaint();
      wrap.classList.remove('drop-target');
      const typeKey = ev.dataTransfer.getData(FPS_DND_TYPE);
      if (!typeKey || !Store.floor()) return;
      ev.preventDefault();
      const id = placeType(typeKey, feetAt(ev));
      if (id) Store.setTool('select');
    });

    return { paint, fit: onScreen(fit), zoomTo: onScreen(zoomTo), zoomStep: onScreen(zoomStep), deleteSelected: onScreen(deleteSelected),
      finishPoly, cancelPoly, drawSelection: onScreen(drawSelection), placeType };
  }

  /* The API other panels call acts on the plan as it is drawn: a paint still
   * waiting for its frame is drawn first. */
  function onScreen(fn) { return function () { flushPaint(); return fn.apply(this, arguments); }; }

  /* Exported so the properties panel can draw the SAME nodes the plan draws for
   * its variant previews. A picker that renders its options by any other route
   * is a picker that can lie about what you are choosing. */
  return {
    locate: onScreen(locate), inspect: () => onInspect(),
    init, paint, fit: onScreen(fit), refit: onScreen(refit), zoomTo: onScreen(zoomTo), zoomStep: onScreen(zoomStep), deleteSelected: onScreen(deleteSelected),
    finishPoly, cancelPoly, drawSelection: onScreen(drawSelection), roomEdges,
    popPolyPoint, polyCount: () => (polyPts ? polyPts.length : 0), polyPoints: () => (polyPts ? polyPts.map((p) => p.slice()) : []), polyProblem: () => polyProblem,
    usingTouch: () => touching(),
    nudgeRotation: onScreen(nudgeRotation), nudgeSize: onScreen(nudgeSize), nudgePosition: onScreen(nudgePosition),
    duplicateSelected: onScreen(duplicateSelected), alignMulti: onScreen(alignMulti), nodeToEl,
    furnitureBox, resizedBox, frontAngle, knobAt, snapVertex,
    /* BDH: the trace-photo drag in bdh-shell.js works in feet. */
    feetAt: (ev) => feetAt(ev, false),
    /* BDH: feet -> page pixels, for the item toolbars over the plan. */
    screenOf: (x, y) => {
      flushPaint();
      const P = scene ? scene.projector : null;
      if (!P || !svg) return null;
      const r = svg.getBoundingClientRect();
      return { x: r.left + P.X(x) * S.view.zoom, y: r.top + P.Y(y) * S.view.zoom };
    },
    placeType: (typeKey, ft) => { flushPaint(); return placeType(typeKey, ft); },
    /* BDH: autosave holds while a drag is in progress (main.js). */
    busy: () => busy(), holdSave, settle: () => settle(), onRelease: (f) => { releaseHooks.push(f); },
  };
}());
