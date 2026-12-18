# Floor plan device icons

The 15 icons by bdh-ux: ceiling, pendant, chandelier, chandelier_ring (ring
chandelier), sconce, track, strip, stair (stair tread),
lamp, fireplace, flood, shade, fan, heater, switch. The same list is
`schema.ICONS` on the server; an unknown icon is refused on save and drawn
as `switch`.

## Files
- `glyphs.json`: name -> the glyph's SVG body (viewBox `0 0 24 24`, stroke
  `currentColor`, width 2.2, round caps and joins, no fill).
- `bdh-glyphs.svg`: the same glyphs as a sprite (`#bdh-glyph-<name>`).
- `../plan-icons.js` carries the same bodies for the pages
  (`BDHPlanIcons.svg(name)`, `BDHPlanIcons.nodes(name)`).

`test_plan.IconAssetTests` checks the three agree with `schema.ICONS` and
that the table below matches `schema.ICON_KEYWORDS`.

## Button shape
- Round button: the light icons (the first 11).
- Square button: shade, fan, heater and switch.
- The glyph is about half the button.

## How the default icon is guessed
`schema.guess_icon` is the single source. First the domain settles the
icons that can't be anything else: `cover.*` is a shade and `fan.*` is a
fan. Then the rules below run in order against the device's name, then its
area; the first match wins. Words match whole words, with an optional
plural "s". Fan and heater words come first, so "Porch fan" is a fan and
"Patio heaters" a heater. With no match, a `switch.*` is a switch and
anything else a ceiling light. The admin can change the icon at any time;
it belongs to the device, so all its pins use it.

<!-- keyword-table: generated from schema.ICON_KEYWORDS -->
| Words | Icon |
|---|---|
| fan, exhaust | fan |
| heater | heater |
| ring chandelier, ring pendant, led ring | chandelier_ring |
| pendant, island | pendant |
| chandelier | chandelier |
| sconce, wall | sconce |
| track | track |
| stair, stairs, tread, step | stair |
| vanity, shelf, under-cabinet, under cabinet, strip, cove | strip |
| lamp | lamp |
| fireplace, ember | fireplace |
| flood, exterior, landscape, porch | flood |
<!-- /keyword-table -->
