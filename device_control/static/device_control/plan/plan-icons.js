/* Device icons for the floor plan (24x24, stroke currentColor), shared by the guest view
 * and the editor. The final bdh-ux set; the same bodies as icons/glyphs.json (a test
 * checks). Unknown names draw as 'switch'. */
(function (root) {
    'use strict';
    var GLYPHS = {
 "ceiling": "<path d=\"M3 4.5h18\"/><path d=\"M6 4.5a6 6 0 0 0 12 0\"/><path d=\"M12 14v4.5M7.2 12.6 5.3 15.6M16.8 12.6l1.9 3\"/>",
 "pendant": "<path d=\"M12 2v8.5\"/><path d=\"M5.5 17a6.5 6.5 0 0 1 13 0z\"/><path d=\"M10 19.6a2 2 0 0 0 4 0\"/>",
 "chandelier": "<path d=\"M12 2v14\"/><path d=\"M3.5 9.5c0 5.2 17 5.2 17 0\"/><path d=\"M3.5 9.5V6M20.5 9.5V6M7.8 12.4V8.4M16.2 12.4V8.4\"/><circle cx=\"12\" cy=\"18.8\" r=\"1.6\"/>",
 "chandelier_ring": "<path d=\"M9.8 2.4h4.4\"/><path d=\"M10.4 2.6 5 7.9M13.6 2.6 19 7.9M11.3 2.6 8 16.5M12.7 2.6 16 16.5\" stroke-width=\"1.3\"/><ellipse cx=\"12\" cy=\"10\" rx=\"9\" ry=\"3.4\"/><ellipse cx=\"12\" cy=\"18.5\" rx=\"6.2\" ry=\"2.6\"/>",
 "sconce": "<rect x=\"2.5\" y=\"5\" width=\"3.5\" height=\"14\" rx=\"1\"/><path d=\"M6 13.5h3\"/><path d=\"M8.5 9.5h12l-2.4 7h-7.2z\"/><path d=\"M14.5 6.8V4M11 7.2 9.8 5.2M18 7.2l1.2-2\"/>",
 "track": "<path d=\"M2.5 5h19\"/><path d=\"M6 5v2.5M18 5v2.5\"/><path d=\"M3.6 7.5h4.8l1.2 7H2.4zM15.6 7.5h4.8l1.2 7h-7.2z\"/><path d=\"M12 5v3\"/><circle cx=\"12\" cy=\"11\" r=\"2.6\"/>",
 "strip": "<rect x=\"2\" y=\"6.5\" width=\"20\" height=\"5.5\" rx=\"2.75\"/><path d=\"M6.5 9.25h0M10 9.25h0M14 9.25h0M17.5 9.25h0\"/><path d=\"M6.5 15.5 5.5 19M12 15.5V19M17.5 15.5l1 3.5\"/>",
 "stair": "<path d=\"M2 4.5h10\"/><path d=\"M7 4.5V12h10\"/><path d=\"M12 12v7.5h10\"/><path d=\"M8.1 5.6H12l1.6 5.3H8.1zM13.1 13.1H17l1.6 5.3h-5.5z\" fill=\"currentColor\" stroke=\"none\" fill-opacity=\".45\"/>",
 "lamp": "<path d=\"M7.5 3h9l3 7.5h-15z\"/><path d=\"M12 10.5v9M7.5 21h9\"/>",
 "fireplace": "<path d=\"M12 2.8c.6 3.2 5.2 5.2 5.2 10.4a5.2 5.2 0 0 1-10.4 0c0-2.8 1.6-3.8 2-6 1.3 1 2 2.6 2 4.2 1.2-2 1.7-5.2 1.2-8.6z\"/><path d=\"M4.5 21h15\"/>",
 "flood": "<rect x=\"2.5\" y=\"4\" width=\"11\" height=\"8\" rx=\"1.5\"/><path d=\"M16.5 5l4.5-1.5M16.5 8h5M16.5 11l4.5 1.5\"/><path d=\"M8 12v6.5M4.5 20.5h7\"/>",
 "shade": "<path d=\"M3 4h18\"/><path d=\"M5 4v10h14V4\"/><path d=\"M5 8h14M5 11h14\" stroke-opacity=\".5\"/><path d=\"M12 14v3.5\"/><circle cx=\"12\" cy=\"19.2\" r=\"1.3\"/>",
 "fan": "<circle cx=\"12\" cy=\"12\" r=\"1.9\"/><path d=\"M12 10.1C10.6 5.4 12.3 2.6 15 3.2c2.3.5 1.8 4.3-3 6.9\"/><path d=\"M13.7 13c4.6 1.3 6.3 4.3 4.4 6.1-1.7 1.6-4.6-.6-5.7-5.6\"/><path d=\"M10.3 13c-4.8.6-7.2 3-6.3 5.3.8 2.1 4.5 1.4 6.8-3.2\"/>",
 "heater": "<path d=\"M7.5 3.5c-1.6 2 1.6 4 0 6s1.6 4 0 6\"/><path d=\"M12 3.5c-1.6 2 1.6 4 0 6s1.6 4 0 6\"/><path d=\"M16.5 3.5c-1.6 2 1.6 4 0 6s1.6 4 0 6\"/><path d=\"M4.5 20h15\"/>",
 "switch": "<rect x=\"5.5\" y=\"2.5\" width=\"13\" height=\"19\" rx=\"2.5\"/><rect x=\"9.5\" y=\"6\" width=\"5\" height=\"6.5\" rx=\"1\"/><path d=\"M12 16.5v1.5\"/>"
};
    root.BDHPlanIcons = {
        names: Object.keys(GLYPHS),
        svg: function (name, cls) {
            var body = GLYPHS[name] || GLYPHS['switch'];
            return '<svg class="' + (cls || 'dcp-ico') + '" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + body + '</svg>';
        },
        /* The glyph as plain {tag, attrs} nodes, for the editor canvas,
         * which builds SVG from node lists. Parsed once per name. */
        nodes: function (name) {
            var key = GLYPHS[name] ? name : 'switch';
            if (cache[key]) return cache[key];
            var doc = new DOMParser().parseFromString('<svg xmlns="http://www.w3.org/2000/svg">' + GLYPHS[key] + '</svg>', 'image/svg+xml');
            var out = [];
            var kids = doc.documentElement.children;
            for (var i = 0; i < kids.length; i++) {
                var attrs = {};
                for (var j = 0; j < kids[i].attributes.length; j++) attrs[kids[i].attributes[j].name] = kids[i].attributes[j].value;
                out.push({ tag: kids[i].tagName, attrs: attrs });
            }
            cache[key] = out;
            return out;
        }
    };
    var cache = {};
})(window);
