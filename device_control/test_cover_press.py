"""#80: a cover's Up / Stop / Down on the floor plan answers every press.

Browser tests of what a guest SEES: each button is found by its place in the
panel (first, second, third), never by a class or attribute this fix added,
and its colour is read from the rendered pixels. So the same tests run against
a build without the fix fail where the feedback is missing (after the press,
after a redraw), not on a missing hook.
"""

import base64
import io
import os
import shutil
import tempfile
import threading
import time
import uuid
from unittest.mock import patch

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings, tag
from django.urls import reverse

from .plan import store
from .test_plan import Doc, FakeHA

LEFT = "cover.left_deck_roller_shade"
NAME = "Left Deck Roller Shade"

# The look of each phase (bdh-ux, #80 comment 8292944640).
COLOURS = {
    "idle": (0x17, 0x22, 0x38),
    "blue": (0x1D, 0x6F, 0xC0),
    "green": (0x15, 0x80, 0x3D),
    "red": (0xB9, 0x1C, 0x1C),
    "amber": (0xB4, 0x53, 0x09),
}
LONG = {"sent": 60000, "result": 60000, "no_reply": 60000, "poll": 60000}
SIZES = ((1920, 1080), (1440, 900), (390, 844))

# The panel's buttons in order, as a guest sees them: visible and enabled.
BUTTONS_JS = """
    const p = document.querySelector('.dcp-panel[role="dialog"]');
    if (!p) return [];
    return [...p.querySelectorAll('button')].filter(b => {
      const r = b.getBoundingClientRect();
      return r.width > 0 && r.height > 0 && !b.disabled && getComputedStyle(b).visibility !== 'hidden';
    });"""
RECT_JS = "const bs = (function () {" + BUTTONS_JS + "})(); return bs[arguments[0]].getBoundingClientRect().toJSON();"
TOASTS_JS = """
    window.__toasts = [];
    if (window.bdh && typeof bdh.toast === 'function' && !bdh.toast.__rec) {
      const o = bdh.toast;
      bdh.toast = function (m) { __toasts.push(String(m)); return o.apply(this, arguments); };
      bdh.toast.__rec = true;
    }
    new MutationObserver(() => { const t = document.getElementById('dcp-toast'), m = t && t.textContent.trim();
        if (m && t.classList.contains('show') && __toasts[__toasts.length - 1] !== m) __toasts.push(m); })
      .observe(document.body, {subtree: true, childList: true, attributes: true, characterData: true});"""


def U():
    return str(uuid.uuid4())


@tag("selenium")
class CoverPressFeedbackBrowserTests(StaticLiveServerTestCase):
    """The deck screens (supported_features 11, assumed state, no position)
    on an Outside floor, pressed in a real browser on the wall screen, a
    desktop and a phone. The hub's HA call is held in the server until the
    test lets it answer, so "waiting" lasts as long as the test needs."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from selenium import webdriver
        from tests.selenium_helpers import get_chrome_options
        cls.browser = webdriver.Chrome(options=get_chrome_options())

    @classmethod
    def tearDownClass(cls):
        cls.browser.quit()
        super().tearDownClass()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._settings(LONG)
        doc = Doc().build()
        deck = U()
        doc["floors"].append({"id": deck, "name": "Deck", "order": 3, "kind": "outside"})
        self.left = U()
        doc["devices"].append({"id": self.left, "entity_id": LEFT, "label": NAME, "icon": "shade",
                               "kind": "shade", "floor": deck, "counts_as": "outside",
                               "in_floor_off": False, "hidden": False, "in_more_controls": False})
        doc["pins"].append({"id": U(), "device": self.left, "floor": deck, "x": 120, "y": 80})
        d = store.ensure_draft()
        store.publish(store.save_draft(doc, d.revision).revision)
        self.ha = FakeHA({LEFT: {"state": "closed", "attributes": {
            "supported_features": 11, "assumed_state": True, "friendly_name": NAME}}})
        p = patch("device_control.plan_views.get_entity_states", side_effect=self.ha)
        p.start()
        self.addCleanup(p.stop)
        # HA's side: each call is recorded; call n waits on gates[n] if set
        # and answers results[n] (default: accepted).
        self.calls, self.gates, self.results = [], {}, {}
        self.lock = threading.Lock()

        def call_service(domain, service, eid, **kw):
            with self.lock:
                self.calls.append(service)
                n = len(self.calls)
            gate = self.gates.get(n)
            if gate is not None:
                gate.wait(30)
            return self.results.get(n, (True, None))
        p = patch("device_control.plan_views.call_service", side_effect=call_service)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(lambda: [g.set() for g in self.gates.values()])

    def _settings(self, press_ms):
        o = override_settings(DATA_DIR=self.tmp, DC_PRESS_FEEDBACK=press_ms)
        o.enable()
        self.addCleanup(o.disable)

    def hold(self, n):
        """HA's answer to the n-th call waits until the returned event is set."""
        self.gates[n] = threading.Event()
        return self.gates[n]

    # ── the browser ────────────────────────────────────────────────────

    def _size(self, w, h):
        b = self.browser
        b.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
            "width": w, "height": h, "deviceScaleFactor": 1, "mobile": w <= 600})
        self.addCleanup(b.execute_cdp_cmd, "Emulation.clearDeviceMetricsOverride", {})
        return b

    def _open(self, w=1920, h=1080):
        """The guest page, Outside, the Left screen's panel open."""
        from selenium.webdriver.support.ui import WebDriverWait
        b = self._size(w, h)
        wait = WebDriverWait(b, 15)
        for _ in range(4):
            b.get(self.live_server_url + reverse("device_control"))
            wait.until(lambda x: x.execute_script(
                "const r = document.getElementById('dc-plan'); return !!r && r.dataset.states === 'ready';"))
            # A fresh test browser can come up without its session cookie
            # (the hub's 403 csrf page): load again until a POST gets JSON.
            ok = b.execute_async_script("""
                const done = arguments[arguments.length - 1], r = document.getElementById('dc-plan');
                fetch(r.dataset.actionUrl, {method: 'POST', credentials: 'same-origin',
                    headers: {'Content-Type': 'application/json', 'X-CSRFToken': r.dataset.csrf || ''},
                    body: JSON.stringify({device_id: 'none', plan_revision: -1, action: 'stop'})})
                  .then(x => x.json()).then(() => done(true), () => done(false));""")
            if ok:
                break
        self.assertTrue(ok, "the page never got a session cookie")
        wait.until(lambda x: x.execute_script("""
            const s = [...document.querySelectorAll('.dcp-seg-btn')].find(e => e.textContent.trim() === 'Outside');
            if (!s) return false; s.click(); return true;"""))
        b.execute_script(TOASTS_JS)
        if os.environ.get("DC_CPU_THROTTLE"):   # a slow CI runner, on builder.mi
            b.execute_cdp_cmd("Emulation.setCPUThrottlingRate", {"rate": float(os.environ["DC_CPU_THROTTLE"])})
        self._open_panel()
        return b

    def _open_panel(self):
        from selenium.webdriver.support.ui import WebDriverWait
        b = self.browser
        sel = '.dcp-layer .dcp-btn[data-device="%s"]' % self.left
        r = WebDriverWait(b, 15).until(lambda x: x.execute_script(
            "const e = document.querySelector(arguments[0]); return e && e.getBoundingClientRect().toJSON();", sel))
        self._click_at(r["left"] + r["width"] / 2, r["top"] + r["height"] / 2)
        WebDriverWait(b, 10).until(lambda x: [t.text.strip() for t in x.execute_script(BUTTONS_JS)]
                                   == ["Up", "Stop", "Down"])
        self.assertIn(NAME, b.execute_script(
            "return document.querySelector('.dcp-panel[role=\"dialog\"]').textContent"))

    def _mouse(self, kind, x, y):
        self.browser.execute_cdp_cmd("Input.dispatchMouseEvent", {
            "type": kind, "x": x, "y": y, "button": "left" if kind != "mouseMoved" else "none",
            "buttons": 1 if kind == "mousePressed" else 0, "clickCount": 1})

    def _click_at(self, x, y):
        self._mouse("mouseMoved", x, y)
        self._mouse("mousePressed", x, y)
        self._mouse("mouseReleased", x, y)

    def _centre(self, i):
        r = self.browser.execute_script(RECT_JS, i)
        return r["left"] + r["width"] / 2, r["top"] + r["height"] / 2

    def _tap(self, i):
        """A real click in the middle of the i-th button, then the pointer
        and focus leave it (no hover or focus look in the samples)."""
        self._click_at(*self._centre(i))
        self._away()

    def _away(self):
        self._mouse("mouseMoved", 1, 1)
        self.browser.execute_script("document.activeElement && document.activeElement.blur()")

    def _key(self, kind, key, repeat=False):
        codes = {"Enter": ("Enter", 13, "\r"), " ": ("Space", 32, " "), "Tab": ("Tab", 9, "")}
        code, vk, text = codes[key]
        ev = {"type": kind, "key": key, "code": code, "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk}
        if kind == "keyDown" and text:
            ev["text"] = text
        if repeat:
            ev["autoRepeat"] = True
        self.browser.execute_cdp_cmd("Input.dispatchKeyEvent", ev)

    def _touch(self, kind, x=None, y=None):
        pts = [] if x is None else [{"x": x, "y": y, "id": 1, "radiusX": 4, "radiusY": 4, "force": 1}]
        self.browser.execute_cdp_cmd("Input.dispatchTouchEvent", {"type": kind, "touchPoints": pts})

    def _touch_on(self):
        b = self.browser
        b.execute_cdp_cmd("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5})
        self.addCleanup(b.execute_cdp_cmd, "Emulation.setTouchEmulationEnabled", {"enabled": False})

    def _value(self):
        return self.browser.execute_script(
            "const v = document.querySelector('.dcp-panel .dcp-panel-value'); return v && v.textContent.trim();")

    def _said(self):
        """What the page's persistent status line (not the toast) says now."""
        return self.browser.execute_script("""
            return [...document.querySelectorAll('#dc-plan [role="status"]')]
              .filter(e => e.id !== 'dcp-toast').map(e => e.textContent.trim()).filter(Boolean);""")

    def _pixel(self, x, y):
        from PIL import Image
        shot = self.browser.execute_cdp_cmd("Page.captureScreenshot", {
            "format": "png", "clip": {"x": x, "y": y, "width": 1, "height": 1, "scale": 1}})
        img = Image.open(io.BytesIO(base64.b64decode(shot["data"]))).convert("RGB")
        return img.getpixel((0, 0))

    def colour(self, i):
        """The i-th button's fill as drawn: 12 px in from its left edge,
        halfway down (clear of the label and of the press scale)."""
        r = self.browser.execute_script(RECT_JS, i)
        px = self._pixel(r["left"] + 12, r["top"] + r["height"] / 2)
        for name, rgb in COLOURS.items():
            if all(abs(a - b) <= 12 for a, b in zip(px, rgb)):
                return name
        return "#%02x%02x%02x" % px

    def wait_colour(self, i, name, timeout=5):
        end = time.monotonic() + timeout
        while True:
            got = self.colour(i)
            if got == name:
                return
            if time.monotonic() > end:
                self.fail("button %d is %s, not %s" % (i, got, name))
            time.sleep(0.1)

    def _steady(self, i, name, secs=1.0):
        """The i-th button stays `name` for `secs` (sampled)."""
        end = time.monotonic() + secs
        while time.monotonic() < end:
            self.assertEqual(self.colour(i), name, "button %d" % i)
            time.sleep(0.15)

    def _states_fetched(self):
        """One states read from the server, applied (a poll)."""
        from selenium.webdriver.support.ui import WebDriverWait
        b = self.browser
        b.execute_script("""const r = document.getElementById('dc-plan'); r.dataset.states = 'again';
            document.dispatchEvent(new Event('visibilitychange'));""")
        WebDriverWait(b, 10).until(lambda x: x.execute_script(
            "return document.getElementById('dc-plan').dataset.states === 'ready'"))

    def _redraw(self):
        """A poll that rebuilds the panel: wait until the old buttons are gone."""
        from selenium.webdriver.support.ui import WebDriverWait
        b = self.browser
        b.execute_script("window.__old = (function () {" + BUTTONS_JS + "})();")
        self._states_fetched()
        WebDriverWait(b, 10).until(lambda x: x.execute_script(
            "return window.__old.length === 3 && window.__old.every(e => !e.isConnected)"))
        self.assertEqual(len(b.execute_script(BUTTONS_JS)), 3)

    def _wait_calls(self, n):
        from selenium.webdriver.support.ui import WebDriverWait
        WebDriverWait(self.browser, 10).until(lambda x: len(self.calls) >= n)
        self.assertEqual(len(self.calls), n, self.calls)

    def toasts(self):
        return self.browser.execute_script("return window.__toasts || []")

    def _wait_toast(self, msg, timeout=3):
        """The toast says msg. It is drawn in the same task as the button's
        colour, but a test reads pixels and the DOM in separate calls:
        wait for it rather than sample it once."""
        from selenium.common.exceptions import TimeoutException
        from selenium.webdriver.support.ui import WebDriverWait
        try:
            WebDriverWait(self.browser, timeout).until(lambda x: msg in self.toasts())
        except TimeoutException:
            self.fail("no toast %r; toasts: %r" % (msg, self.toasts()))

    def _shot(self, name):
        out = os.environ.get("DC_SHOTS")
        if out:
            self.browser.save_screenshot(os.path.join(out, name))

    # ── the tests ──────────────────────────────────────────────────────

    def test_a_press_stays_blue_through_a_redraw_then_turns_green(self):
        """The class of #80: a press with no visible answer. Each of Up,
        Stop and Down in turn is clicked and HA holds its answer; after a
        poll has rebuilt the panel, that button is still blue (the other
        two are not), no hit target has moved or shrunk, and when HA
        accepts it turns green and a screen reader hears "sent". Up goes
        first: without the fix, its blue after the redraw is the first
        thing that fails."""
        actions = ["open_cover", "stop_cover", "close_cover"]
        words = ["Up", "Stop", "Down"]
        for w, h in SIZES:
            with self.subTest(width=w):
                self.calls.clear()
                self.gates.clear()
                self._open(w, h)
                self._shot("cover-idle-%d.png" % w)
                before = [self.browser.execute_script(RECT_JS, i) for i in range(3)]
                for n, i in enumerate((0, 1, 2), start=1):
                    gate = self.hold(n)
                    self._tap(i)
                    self._wait_calls(n)
                    self.assertEqual(self.calls, actions[:n])
                    if i == 0:
                        self._shot("cover-pressed-%d.png" % w)
                    self._redraw()
                    self._steady(i, "blue", 0.6)
                    self.assertEqual([self.colour(j) for j in range(3) if j != i], ["idle", "idle"])
                    self._same_targets(before)
                    gate.set()
                    self.wait_colour(i, "green")
                    if i == 0:
                        self._shot("cover-sent-%d.png" % w)
                    self.assertEqual([self.colour(j) for j in range(3) if j != i], ["idle", "idle"])
                    self._same_targets(before)
                    from selenium.webdriver.support.ui import WebDriverWait
                    WebDriverWait(self.browser, 3).until(
                        lambda x: self._said() == ["%s: %s sent" % (NAME, words[i])])
                    self.assertEqual(self.calls, actions[:n])
                self.assertEqual(self.toasts(), [])

    def _same_targets(self, before):
        """Every button's hit target is the button as it was, to its edges."""
        for i in range(3):
            r = self.browser.execute_script(RECT_JS, i)
            for k in ("left", "top", "width", "height"):
                self.assertAlmostEqual(r[k], before[i][k], delta=0.5, msg=(i, k))
            hit = self.browser.execute_script("""
                const bs = (function () {""" + BUTTONS_JS + """})(), b = bs[arguments[0]],
                      r = b.getBoundingClientRect(), y = r.top + r.height / 2;
                const at = (x, y) => { const e = document.elementFromPoint(x, y); return !!e && (e === b || b.contains(e)); };
                return at(r.left + 2, y) && at(r.right - 2, y) && at(r.left + r.width / 2, r.top + 2)
                       && at(r.left + r.width / 2, r.bottom - 2);""", i)
            self.assertTrue(hit, "button %d's edges don't take the press" % i)

    def test_a_press_held_across_a_redraw_sends_once_from_the_pressed_button(self):
        """A poll lands while the finger (or mouse) is still down: the
        button is already blue, and letting go sends that button's command
        once."""
        for w, h in ((1920, 1080), (390, 844)):
            with self.subTest(width=w):
                self.calls.clear()
                self._open(w, h)
                x, y = self._centre(0)
                self._mouse("mouseMoved", x, y)
                self._mouse("mousePressed", x, y)
                self.assertEqual(self.colour(0), "blue")
                self._states_fetched()
                self.assertEqual(self.colour(0), "blue")
                self._mouse("mouseReleased", x, y)
                self._away()
                self._wait_calls(1)
                self.assertEqual(self.calls, ["open_cover"])
                self.wait_colour(0, "green")

    def test_a_press_let_go_off_the_button_sends_nothing(self):
        """Pressed, then dragged off (to empty space, or onto Stop) and let
        go: nothing is sent, the button is plain again, and the panel
        redraws as usual (the press no longer holds it)."""
        self._open()
        for to in ("away", "stop"):
            with self.subTest(to=to):
                x, y = self._centre(0)
                self._mouse("mouseMoved", x, y)
                self._mouse("mousePressed", x, y)
                self.assertEqual(self.colour(0), "blue")
                tx, ty = (5, 5) if to == "away" else self._centre(1)
                self._mouse("mouseMoved", tx, ty)
                self._mouse("mouseReleased", tx, ty)
                self._away()
                time.sleep(0.5)
                self.assertEqual(self.calls, [])
                self.assertEqual([self.colour(i) for i in range(3)], ["idle"] * 3)
                self._redraw()

    def test_not_sent_is_red_with_a_toast(self):
        """Refused before anything went to HA (the screen isn't responding):
        red "Not sent" and the toast, no call."""
        self._open()
        # The app on its own port (no hub around it): the page's own toast.
        self.browser.execute_script("if (window.bdh) bdh.toast = function () { return false; };")
        self.ha.states[LEFT] = {"state": "unavailable", "attributes": {"supported_features": 11}}
        self._tap(2)
        self.wait_colour(2, "red")
        self._shot("cover-not-sent-1920.png")
        self.assertEqual(self.calls, [])
        self._wait_toast("Not sent: %s. Try again." % NAME)
        self.assertEqual(self.browser.execute_script(BUTTONS_JS)[2].text.strip(), "Not sent")
        # Read out once, by the toast (a polite status), not by the status line too.
        t = self.browser.execute_script(
            "const t = document.getElementById('dcp-toast'); return [t.getAttribute('role'), t.getAttribute('aria-live')];")
        self.assertEqual(t, ["status", "polite"])
        time.sleep(0.3)
        self.assertEqual(self._said(), [])

    def test_errors_are_read_from_one_status_region_mounted_before_any_command(self):
        """The app on its own port: its toast is a polite status region
        that is on the page, empty, before any press (a region created and
        filled at once can go unread). The first "Not sent" and the same
        one again each reach it once, and nothing else reads them out."""
        b = self._open()
        b.execute_script("if (window.bdh) bdh.toast = function () { return false; };")
        region = b.execute_script("""
            const t = document.getElementById('dcp-toast');
            if (!t) return null;
            window.__region = t; window.__heard = []; window.__blank = 0;
            // Every change to the region: its words, and whether it was ever
            // shown empty (a toast with no message).
            new MutationObserver(() => { const m = t.textContent.trim(); if (m) __heard.push(m);
                if (t.classList.contains('show') && !m) __blank++; })
              .observe(t, {childList: true, characterData: true, subtree: true, attributes: true});
            return [t.getAttribute('role'), t.getAttribute('aria-live'), t.textContent,
                    document.querySelectorAll('#dcp-toast').length];""")
        self.assertEqual(region, ["status", "polite", "", 1])
        self.ha.states[LEFT] = {"state": "unavailable", "attributes": {"supported_features": 11}}
        msg = "Not sent: %s. Try again." % NAME
        from selenium.webdriver.support.ui import WebDriverWait
        for n in (1, 2):
            self._tap(2)
            self.wait_colour(2, "red")
            WebDriverWait(b, 3).until(lambda x: len(x.execute_script("return __heard")) >= n)
            time.sleep(0.3)
            self.assertEqual(b.execute_script("return __heard"), [msg] * n)
            self.assertEqual(b.execute_script("return __blank"), 0)
            self.assertTrue(b.execute_script(
                "return document.getElementById('dcp-toast') === __region && document.querySelectorAll('#dcp-toast').length === 1"))
            self.assertEqual(self._said(), [])
        self.assertEqual(self.calls, [])

    def test_an_error_after_sending_is_amber_and_not_retried(self):
        """HA got the call and then failed (the hub's 502): it may have
        moved, so amber "Not confirmed", and nothing is sent again."""
        self.results[1] = (False, "boom")
        self._open()
        self._tap(0)
        self.wait_colour(0, "amber")
        self._wait_toast("No reply about %s. Look outside to check." % NAME)
        time.sleep(1)
        self.assertEqual(self.calls, ["open_cover"])

    def test_a_reply_lost_offline_is_amber_never_red(self):
        """The command reached the hub, then the phone went offline and the
        reply was lost: "Not confirmed" (amber), never "Not sent"."""
        b = self._open(390, 844)
        b.execute_script("""
            const f = window.fetch, url = document.getElementById('dc-plan').dataset.actionUrl;
            window.fetch = function (u) {
              const p = f.apply(this, arguments);
              if (String(u).indexOf(url) < 0) return p;
              return p.then(() => { throw new TypeError('Failed to fetch'); });
            };""")
        gate = self.hold(1)
        self._tap(0)
        self._wait_calls(1)
        b.execute_cdp_cmd("Network.enable", {})
        b.execute_cdp_cmd("Network.emulateNetworkConditions", {
            "offline": True, "latency": 0, "downloadThroughput": -1, "uploadThroughput": -1})
        self.addCleanup(b.execute_cdp_cmd, "Network.emulateNetworkConditions", {
            "offline": False, "latency": 0, "downloadThroughput": -1, "uploadThroughput": -1})
        gate.set()
        self.wait_colour(0, "amber")
        self._shot("cover-not-confirmed-390.png")
        self.assertNotIn("red", [self.colour(i) for i in range(3)])
        self._wait_toast("No reply about %s. Look outside to check." % NAME)
        self.assertEqual(self.calls, ["open_cover"])

    def test_no_reply_in_time_is_amber_and_a_late_reply_changes_nothing(self):
        self._settings(dict(LONG, no_reply=1500))
        gate = self.hold(1)
        self._open()
        self._tap(0)
        self.assertEqual(self.colour(0), "blue")
        self.wait_colour(0, "amber", timeout=4)
        self._shot("cover-no-reply-1920.png")
        gate.set()
        self._steady(0, "amber", 1.5)
        self.assertEqual(self.calls, ["open_cover"])

    def test_stop_while_up_is_waiting_takes_over(self):
        """Stop works while Up is blue; Up's answer, good or bad, arriving
        after Stop was pressed changes nothing on screen."""
        for up_result in ((True, None), (False, "boom")):
            with self.subTest(up=up_result[0]):
                self.calls.clear()
                self.results.clear()
                self.results[1] = up_result
                up, stop = self.hold(1), self.hold(2)
                self._open()
                self._tap(0)
                self._wait_calls(1)
                self._tap(1)
                self._wait_calls(2)
                self.assertEqual(self.calls, ["open_cover", "stop_cover"])
                self.wait_colour(1, "blue")
                self.assertEqual(self.colour(0), "idle")
                self._shot("cover-stop-over-up-1920.png")
                up.set()
                time.sleep(0.8)
                self._redraw()
                self.assertEqual([self.colour(i) for i in range(3)], ["idle", "blue", "idle"])
                self.assertEqual(self.toasts(), [])
                stop.set()
                self.wait_colour(1, "green")
                self.assertEqual(self.colour(0), "idle")

    def test_keyboard_enter_and_space_press_and_a_space_tabbed_away_sends_nothing(self):
        b = self._open()
        gate = self.hold(1)
        b.execute_script("arguments[0].focus()", b.execute_script(BUTTONS_JS)[0])
        self._key("keyDown", "Enter")
        self._key("keyUp", "Enter")
        self._wait_calls(1)
        self._away()
        self._redraw()
        self.assertEqual(self.colour(0), "blue")
        # Space held on Down, then Tab: no click, nothing sent.
        b.execute_script("arguments[0].focus()", b.execute_script(BUTTONS_JS)[2])
        self._key("keyDown", " ")
        self._key("keyDown", "Tab")
        self._key("keyUp", "Tab")
        self._key("keyUp", " ")
        self._away()
        time.sleep(0.5)
        self.assertEqual(self.calls, ["open_cover"])
        self.assertEqual(self.colour(2), "idle")
        # Space on Stop: sent.
        b.execute_script("arguments[0].focus()", b.execute_script(BUTTONS_JS)[1])
        self._key("keyDown", " ")
        self._key("keyUp", " ")
        self._wait_calls(2)
        self.assertEqual(self.calls, ["open_cover", "stop_cover"])
        gate.set()

    def test_touches_that_never_click_send_nothing_and_let_the_panel_redraw(self):
        """A finger on the phone: a tap sends; a touch slid off the button
        (the button keeps the touch), a cancelled touch, and a touch whose
        click never comes (a spoiled tap) send nothing, draw the button
        plain again, and polls rebuild the panel again."""
        self._open(390, 844)
        self._touch_on()
        b = self.browser
        # A tap: sent once.
        x, y = self._centre(0)
        self._touch("touchStart", x, y)
        self.assertEqual(self.colour(0), "blue")
        self._touch("touchEnd")
        self._wait_calls(1)
        self.wait_colour(0, "green")
        self.calls.clear()
        for how in ("slid off", "cancelled", "no click"):
            with self.subTest(how=how):
                if how == "no click":
                    b.execute_script("""window.__eat = e => { if (e.target.closest && e.target.closest('.dcp-panel'))
                        e.stopImmediatePropagation(); };
                        window.addEventListener('click', __eat, true);""")
                x, y = self._centre(2)
                self._touch("touchStart", x, y)
                self.assertEqual(self.colour(2), "blue")
                if how == "slid off":
                    self._touch("touchMove", 5, 5)
                    self._touch("touchEnd")
                elif how == "cancelled":
                    self._touch("touchCancel")
                else:
                    self._touch("touchEnd")
                time.sleep(0.8)
                if how == "no click":
                    b.execute_script("window.removeEventListener('click', __eat, true)")
                self.assertEqual(self.calls, [])
                self.assertEqual(self.colour(2), "idle")
                self._redraw()
                self.assertEqual(self.calls, [])

    def test_space_held_through_a_redraw_then_tab_sends_nothing(self):
        """Space held on Down while a poll arrives (the press holds the
        redraw), then Tab away: no click, nothing sent, and the panel
        rebuilds on the next poll."""
        b = self._open()
        b.execute_script("arguments[0].focus()", b.execute_script(BUTTONS_JS)[2])
        self._key("keyDown", " ")
        self.assertEqual(self.colour(2), "blue")
        self._states_fetched()
        self.assertEqual(self.colour(2), "blue")
        self._key("keyDown", "Tab")
        self._key("keyUp", "Tab")
        self._key("keyUp", " ")
        self._away()
        time.sleep(0.5)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.colour(2), "idle")
        self._redraw()
        self.assertEqual(self.calls, [])

    def test_a_held_enter_sends_once_even_after_a_fast_reply(self):
        """Enter held down: HA accepts at once, the panel is rebuilt with
        the keyboard back on Up, and the key's repeats send nothing more."""
        b = self._open()
        b.execute_script("arguments[0].focus()", b.execute_script(BUTTONS_JS)[0])
        self._key("keyDown", "Enter")
        self._wait_calls(1)
        self.wait_colour(0, "green")
        self._redraw()
        self.assertEqual(b.execute_script(
            "return document.activeElement === (function () {" + BUTTONS_JS + "})()[0]"), True)
        for _ in range(4):
            self._key("keyDown", "Enter", repeat=True)
            time.sleep(0.1)
        self._key("keyUp", "Enter")
        time.sleep(0.5)
        self.assertEqual(self.calls, ["open_cover"])

    def test_an_older_slider_answer_leaves_a_newer_cover_press_alone(self):
        """A screen that can be positioned keeps its slider above the three
        buttons. The slider's command is still out when Stop is pressed;
        the slider's failure then neither rolls the reading back nor ends
        Stop's hold (a poll's reading waits)."""
        self.ha.states[LEFT] = {"state": "open", "attributes": {
            "supported_features": 15, "current_position": 40, "friendly_name": NAME}}
        self.results[1] = (False, "boom")
        slider, stop = self.hold(1), self.hold(2)
        b = self._open()
        self.assertEqual(len(b.execute_script(
            "return document.querySelectorAll('.dcp-panel[role=\"dialog\"] [role=\"slider\"]')")), 1)
        self.assertEqual(self._value(), "40% open")
        b.execute_script("""const s = document.querySelector('.dcp-panel [role="slider"]'); s.focus();
            s.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowUp', bubbles: true}));""")
        self._wait_calls(1)
        self.assertEqual(self._value(), "50% open")
        self._tap(1)
        self._wait_calls(2)
        self.assertEqual(self.calls[1], "stop_cover")
        self.ha.states[LEFT]["attributes"]["current_position"] = 70
        slider.set()
        time.sleep(0.6)
        self.assertEqual(self._value(), "50% open")
        self._states_fetched()
        self.assertEqual(self._value(), "50% open")
        self.assertEqual(self.colour(1), "blue")
        stop.set()
        self.wait_colour(1, "green")

    def test_a_blue_button_pressed_again_does_nothing_and_a_green_one_sends_again(self):
        gate = self.hold(1)
        self._open()
        self._tap(0)
        self._wait_calls(1)
        self._tap(0)
        time.sleep(0.5)
        self.assertEqual(self.calls, ["open_cover"])
        gate.set()
        self.wait_colour(0, "green")
        self._tap(0)
        self._wait_calls(2)
        self.assertEqual(self.calls, ["open_cover", "open_cover"])

    def test_the_press_survives_closing_and_reopening_the_panel(self):
        gate = self.hold(1)
        b = self._open()
        self._tap(0)
        self._wait_calls(1)
        b.execute_script("document.querySelector('.dcp-stage').click()")
        self.assertEqual(b.execute_script(BUTTONS_JS), [])
        self._open_panel()
        self._away()
        self.assertEqual(self.colour(0), "blue")
        gate.set()
        self.wait_colour(0, "green")

    def test_green_ends_and_the_screen_state_shows_again(self):
        """After "Sent" the button is plain again, and HA's reading (these
        screens report what they were last told) reaches the panel through
        the read the press schedules 2.5 s after HA accepts. The regular
        poll is slowed to a minute here, so only that read can bring it."""
        self._settings(dict(LONG, sent=800))
        b = self._open()
        self.assertEqual(self._value(), "Down")
        self._tap(0)
        self._wait_calls(1)
        self.ha.states[LEFT] = {"state": "open", "attributes": {"supported_features": 11, "assumed_state": True}}
        self.wait_colour(0, "green")
        accepted = time.monotonic()
        self.wait_colour(0, "idle", timeout=4)
        self.assertEqual(b.execute_script(BUTTONS_JS)[0].text.strip(), "Up")
        if time.monotonic() - accepted < 1.8:
            self.assertEqual(self._value(), "Down")   # held until the scheduled read
        from selenium.webdriver.support.ui import WebDriverWait
        WebDriverWait(b, 4.5).until(lambda x: self._value() == "Up")
        self.assertLess(time.monotonic() - accepted, 4.5)
