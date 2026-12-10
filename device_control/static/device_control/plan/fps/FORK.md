# Floorplan Studio fork

The floor plan editor is a port of the browser client of
[Floorplan Studio](https://github.com/karthikbabuks/floorplan-studio)
(Apache-2.0), pinned at commit `13b95a8`. `LICENSE`, `NOTICE` and
`THIRD_PARTY_NOTICES.md` are the upstream files, unchanged.

Only the admin editor (`settings/plan/editor/`) loads these files. The
guest Controls page draws the published plan with our own
`../plan-view.js` and never loads anything from this folder.

## Upstream files, unchanged

`js/shapes.js`, `flooring.js`, `sun.js`, `controls.js`, `lighting.js`,
`plan-scene.js`, `light-canvas.js`, `quality.js`, `annotations.js`,
`project-merge.js`, `store.js`, `room-identity.js`,
`ui-navigation.js`, `input-actions.js`, `css/app.css`, `defaults/*.json`.

## Upstream files, modified (each says so in its header)

- `js/main.js`: no live-update stream (`api/project/stream`), sun, lighting,
  logic, dashboard, import/export, help, theme or benchmark controls. Saves
  go to the BDH draft; a stale save (409) is reported, not merged.
- `js/panels.js`: BDH dialogs instead of the native `confirm()`, optional
  theme picker, BDH device fields in the item panel (`BDHEditor.inspector`
  hook) and `pickEntity` exported for the BDH link button.
- `js/canvas.js`: after the upstream align snap, dragged furniture calls
  `BDHSnap.hug` so it sits against a wall's inner face, not its centreline.
- `js/panels-extra.js`, `js/notes-ui.js`: BDH dialogs instead of the native
  `confirm()`.

## Ours

- `js/api.js`: replaces upstream `api.js`; talks to the Django endpoints
  named on `#fpe-root`.
- `js/bdh-adapter.js`: converts between the BDH plan document and the
  Floorplan Studio project, and trims the library to the device types and
  the doors and windows a BDH plan can hold (`filterLibrary`,
  `filterBoundaries`).
- `js/bdh-editor.js`: dark theme, top bar, Publish check, device fields,
  icon picker.
- `css/bdh-editor.css`: the dark restyle and 48 px touch targets. The
  status bar readouts never wrap the bar: a wrap shortened the canvas, which
  re-fitted and jumped under the pointer.

The tests in `device_control/test_plan.py` (`EditorBrowserTests`) cover
the wall snap and the status bar in a real browser.

## Removed

Upstream `api.js`, `panels-dashboard.js`, `entity-bindings.js`, the server
(`server/`), the add-on packaging and everything outside `app/public/`.
