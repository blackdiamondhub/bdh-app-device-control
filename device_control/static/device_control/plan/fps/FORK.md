# Floorplan Studio fork

The floor plan editor is a port of the browser client of
[Floorplan Studio](https://github.com/karthikbabuks/floorplan-studio)
(Apache-2.0), pinned at commit `13b95a8`. `LICENSE`, `NOTICE` and
`THIRD_PARTY_NOTICES.md` are the upstream files, unchanged.

Only the admin editor (`settings/plan/editor/`) loads these files. The
guest Controls page draws the published plan with our own
`../plan-view.js` and never loads anything from this folder.

## Upstream files, unchanged

Byte for byte as upstream (`floorplan_studio/app/lib/` and
`floorplan_studio/app/public/` at the pinned commit):
`js/shapes.js`, `flooring.js`, `sun.js`, `controls.js`, `lighting.js`,
`light-canvas.js`, `quality.js`, `annotations.js`, `project-merge.js`,
`room-identity.js`, `ui-navigation.js`, `input-actions.js`, `css/app.css`,
`defaults/*.json`.

`device_control/testdata/fps_upstream.json` holds the sha256 of every
upstream file at the pinned commit. `ForkInventoryTests` in
`device_control/test_plan.py` checks that each file listed here as unchanged
matches its hash, that each modified file differs and says so in its header,
and that this list and the manifest agree.

## Upstream files, modified (each says so in its header)

- `js/main.js`: no live-update stream (`api/project/stream`), sun, lighting,
  logic, dashboard, import/export, help, theme or benchmark controls. Saves
  go to the BDH draft; a stale save (409) is reported, not merged. Autosave
  waits while a drag is in progress and runs when it commits or is dropped.
  One save at a time: a save asked for while one is in flight waits for
  its answer (tracked apart from the dirty indicator, which an edit resets).
  A save that fails (network error, 5xx, or no answer by its deadline)
  keeps the work, shows "Draft not saved — retrying" and retries with
  backoff; after a deadline the draft is read back first, so a save that
  landed isn't sent twice. A 409 is checked the same way against every
  payload whose outcome is unknown (a save that committed late or lost its
  answer is ours, and the latest edit goes on top); only a real mismatch is
  a conflict, which is never retried and stops autosave until a reload.
  Leaving the page is
  guarded until the latest edit has been acknowledged (`unsaved()`), not
  just while the dirty indicator shows.
  Delete/Backspace while drawing an outline removes its last corner and
  never reaches the selection, even with no corners left.
- `js/panels.js`: BDH dialogs instead of the native `confirm()`, optional
  theme picker, BDH device fields in the item panel (`BDHEditor.inspector`
  hook) and `pickEntity` exported for the BDH link button.
- `js/canvas.js`: only furniture has size handles (and a keyboard size)
  and a rotate knob; device pins are drawn upright at one fixed size by
  `BDHEditor.pinNodes` and save no turn, so the upstream fixture/device
  resize and rotate are off. A shade bound to a window or door gets a
  48 px hit circle on the button `BDHEditor.overlayNodes` draws there,
  which selects the opening (#59).
  After the upstream align snap, dragged furniture calls
  `BDHSnap.hug` so it sits against a wall's inner face, not its centreline.
  Moving a room, item or group follows the pointer on both axes (grid snap
  per axis; Shift constrains to one axis); the upstream axis latch is kept
  for nothing: a corner drag also follows the pointer on both axes unless
  Shift is held. A room that
  moves (drag, group drag, arrow keys, align) carries its doors and windows
  with it, and the pins and furniture whose centre is inside it; upstream
  left them behind. A corner drag stays on its own side of the opposite corner,
  keeps the doors and windows on each wall where they are in the house,
  slides them onto the wall together (same order, same gaps) when they no
  longer fit (on a wall that turns, the gaps are kept along the wall), and stops before a wall gets shorter than they need. Align
  settles which room carries each pin and piece of furniture before
  anything moves, so each moves once. Pointer positions are
  read against the painted frame only (upstream mixed in the next frame's
  projection while a paint was pending). `busy()` and `holdSave` hold
  autosave while a drag is in progress; a drag that loses its pointer (lost
  capture, a pointerup elsewhere, a mouse back with no button) is committed
  as one undo step before autosave is let go; so is one whose floor is
  switched or whose project is replaced mid-drag, on its own floor, and so is
  one in progress when an undo, redo or any other edit reaches the store
  (autosave is let go only when that store change has finished). Room
  corners are 15 px squares with a 48 px grab target, and a corner moves
  by the pointer's travel from where it was grabbed.
  An "Any shape" outline closes on a press within 24 px of its first
  corner (which lights up, with the cursor pulled onto it), a double press
  on the last corner, Enter or Finish, as one undo step; fewer than three
  corners don't close. Upstream never closed on the first corner (a press
  there added another corner) and a double click added the last corner
  twice. A double press counts only on the last corner itself (6 px), so a
  new corner placed close by is added. Backspace takes back the last corner
  while drawing. An outline the server would refuse (two corners in the
  same place after rounding to the inch, no area, edges crossing) isn't
  closed: it stays open and the coach says why. The check runs the
  adapter's own conversion (`BDHAdapter.checkRoom`), so it sees the outline
  the save would send.
  Openings keep their order from the wall's start corner, so a wall that
  turns past vertical doesn't swap them. The board is the content (or the
  empty floor's patch) with a pane-sized margin on every side and the grid
  across all of it; it holds still during a drag unless the drawing leaves
  it. When it moves its origin, the scroll moves with it so the drawing
  stays put under the pointer, and zooming holds the point under the
  pointer (or the middle of the pane, with no pointer) in plan feet; Fit
  rebuilds the board if a cheap resize left too little margin to centre
  the drawing. The trace photo counts by its turned corners. Fit frames
  the floor's content, or a 40 by 30 ft patch at the origin on an empty
  floor, at no more than 2x, in the part of the pane the tablet's floating
  palette and inspector leave uncovered (however narrow, at whatever zoom
  that takes), and every floor
  switch fits. A rectangle shows its width and depth next to the pointer
  while it is dragged out, with a dark outline so it reads over a trace
  photo. A new door or window takes the type's default
  width from `filterBoundaries` (real sizes, whole inches).
- `js/panels-extra.js`, `js/notes-ui.js`: BDH dialogs instead of the native
  `confirm()`.
- `js/plan-scene.js`: the trace photo in a layer of its own over the room
  floors and under the walls, so rooms drawn on it don't hide it, no daylight fill in the
  editor, mirrored furniture, BDH device pins in place of FPS markers,
  labels and pins a fixed size on screen, an overlay layer for the
  wall-screen marker, a frame (`frameOf`) that grows to take in rooms,
  items, the wall screen and the trace photo moved above or left of the
  origin instead of clipping them, or takes the editor's board outright
  (`opts.board`), a grid over that whole board (`opts.grid.major`), and,
  while a trace photo is shown, a dark outline (`bdh-mark-halo`) under each
  door leaf, swing and window mark.
- `js/store.js` (from `app/public/js/`): `mutate()` keeps a More controls
  device in More controls when its last pin or window is deleted
  (`BDHAdapter.keepMoreControls`). `beforeChange` hooks run before any
  mutate, undo, redo or project swap, so a drag in progress settles first;
  `afterChange` hooks run when the outermost of those has finished.
  Starting the "Any shape" tool clears the selection.

## Ours

- `js/api.js`: replaces upstream `api.js`; talks to the Django endpoints
  named on `#fpe-root`. Each save has a deadline (`timing`) and a client
  save id; `reconcile` reads the draft back after a deadline or a 409 and
  compares it with every payload whose outcome is unknown (a retry of the
  same payload is one entry, and stays in doubt across attempts: a refused
  retry doesn't clear an earlier attempt that timed out; at most 3 are kept). While any is unknown, a
  save is never a no-op: it goes with `fence`, which moves the server
  revision so the in-doubt one can't land on top.
- `js/bdh-adapter.js`: converts between the BDH plan document and the
  Floorplan Studio project, and trims the library to the device types and
  the doors and windows a BDH plan can hold (`filterLibrary`,
  `filterBoundaries`). A door or window it can't place on a wall is
  refused with a message, never dropped. `checkRoom` runs the conversion
  and the server's outline rule for the editor. A room side's wall kind is
  one value (`bdh.sides`) or, when it is in pieces of different kinds,
  `bdh.parts` along it; `sidePieces` cuts a side where each neighbour's
  shared stretch starts and ends, and `setSideKind` sets a stretch on both
  rooms. A corner in the middle of a side that is no room's corner is kept
  in `bdh.splits` with the side's ends, and rides with the side
  (`splitPoints`); one at another room's corner isn't kept, since a save
  cuts at every room's corners wherever they are. `openingSpan` (the
  editor's width clamp) and the save cut at the same points. The save
  checks each opening in whole inches against the walls it built, with the
  server's 1 in allowance, and says "another room" only when the corner it
  crosses is another room's. New ids carry a per-session
  salt, so ids reused by the editor in a later session never collide with
  saved ones.
- `js/bdh-editor.js`: dark theme, top bar, Publish check (any drag in
  progress is finished first), device fields, icon picker, the "retrying"
  save status, and a Close that asks while any edit is unacknowledged.
- `js/bdh-shell.js`: the editor frame (floor tabs, left rail, Floors window,
  trace photo, wall-screen marker, Snap menu, status bar, item toolbar). Its
  handle drags listen on the window, so a handle rebuilt mid-drag doesn't
  strand them, and hold autosave until they commit. A floor switch, a new
  project, Preview, Publish, the trace photo or any store change commits
  them first. A photo corner drag keeps the photo's aspect ratio and the
  grab offset; a press that doesn't move changes nothing. While an
  outline is being drawn the coach says how to finish it, worded for touch
  or mouse, and always has Finish (live from the third corner; until then
  it says "Add at least 3 corners") and Cancel, kept apart from the
  coach's own action button; it also says why an outline can't close.
- `css/bdh-editor.css`: the dark restyle and 48 px touch targets. The
  status bar readouts never wrap the bar: a wrap shortened the canvas, which
  re-fitted and jumped under the pointer. The canvas stack has no margin
  of its own; the board draws it. Room corner squares match the trace
  photo's.

The tests in `device_control/test_plan.py` (`EditorBrowserTests`) cover
the wall snap and the status bar in a real browser.

## Removed

Upstream `api.js`, `panels-dashboard.js`, `entity-bindings.js`, the server
(`server/`), the add-on packaging and everything outside `app/public/`.
