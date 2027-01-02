"""TVs tab: "Internet via USA" (#82). The app side: admin-only views that forward an admin's action
ticket to the hub for this app's own TV keys, and the page's state machine (usa.js).

The hub side (the ticket, the grant, the mapping, the pinned route, the lock, UniFi) is tested in
BlackDiamondHub netroutes; here the hub is bdh_sdk.network_routes.MemoryRoutesBackend.

Code-review checks (#82 rev 4) covered here:
  1 auth:          UsaApiTests.test_status_and_set_refuse_guests_and_non_staff
  2 mapping:       UsaApiTests.test_set_takes_only_this_apps_tv_keys, test_nothing_address_like_reaches_the_hub
  3 confirmation:  UsaApiTests.test_unconfirmed_is_passed_through, UsaBrowserTests (pending, settling,
                   unconfirmed + Check, seq guard, network TVs read-only, tunnel down, route invalid)
"""
import json
import os
from unittest.mock import patch

from bdh_sdk import network_routes as nr
from django.conf import settings as django_settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import TestCase, tag
from django.urls import reverse

from . import usa
from .device_config import TV_DEVICES, USA_TV_KEYS, get_all_entity_ids, usa_tv_key

TICKET = "bdhpt1." + "A" * 40
ROUTE = usa.ROUTE


def tvs(**over):
    """The hub's answer for Sun Peaks: three toggles, two on the USA network (Living Room, Games Room)."""
    rows = [
        {"key": "living_room", "label": "Living Room", "mode": "network", "state": "on"},
        {"key": "master_bedroom", "label": "Master Bedroom", "mode": "toggle", "state": "off"},
        {"key": "basement_master", "label": "Basement Master", "mode": "toggle", "state": "off"},
        {"key": "games_room", "label": "Games Room", "mode": "network", "state": "on"},
        {"key": "office", "label": "Office", "mode": "toggle", "state": "off"},
    ]
    for row in rows:
        row.update(over.get(row["key"], {}))
    return {ROUTE: rows}


class Backend(nr.MemoryRoutesBackend):
    """The memory hub, plus a route state and a way to answer a set with a refusal or 'unconfirmed'."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.route_state = "ok"
        self.refuse = None        # a RouteError code for the next sets
        self.unconfirmed = False  # answer sets with "unconfirmed" and change nothing
        self.extra = {}           # fields a newer hub might add to the status
        self.status_calls = 0

    def _answer(self, route):
        out = super()._answer(route)
        if route in self.tvs:
            out["route_state"] = self.route_state
        out.update(self.extra)
        return out

    def status(self, payload):
        self.status_calls += 1
        return super().status(payload)

    def set(self, payload):
        if self.refuse:
            self.calls.append(dict(payload))
            raise nr.RouteError(self.refuse)
        if self.unconfirmed:
            self.calls.append(dict(payload))
            return {"result": "unconfirmed", "seq": None}
        return super().set(payload)


def install(test, backend=None):
    backend = backend or Backend(tvs())
    nr.set_backend(backend)
    test.addCleanup(nr.set_backend, None)
    return backend


class UsaApiTests(TestCase):
    def setUp(self):
        self.hub = install(self)

    def admin(self):
        user = get_user_model().objects.create_user("usa_admin", password="x", is_staff=True)
        self.client.force_login(user)

    def post(self, body):
        return self.client.post(reverse("device_control_usa_set"), json.dumps(body), content_type="application/json")

    def body(self, **over):
        b = {"tv": "office", "on": True, "request_id": "req-1", "bdh_ticket": TICKET}
        b.update(over)
        return {k: v for k, v in b.items() if v is not _DROP}

    def test_status_and_set_refuse_guests_and_non_staff(self):
        for login in (False, True):
            if login:
                self.client.force_login(get_user_model().objects.create_user("guest", password="x"))
            r = self.client.get(reverse("device_control_usa"))
            self.assertEqual(r.status_code, 403)
            self.assertEqual(r.json()["error"], "admin_only")
            r = self.post(self.body())
            self.assertEqual(r.status_code, 403)
            self.assertEqual(r.json()["error"], "admin_only")
        self.assertEqual(self.hub.calls, [])
        self.assertEqual(self.hub.status_calls, 0)

    def test_the_hubs_signature_decides_not_the_django_user(self):
        """In a container the hub-signed identity decides: a staff user viewing in guest mode, or a
        signature without a literal staff: true or a uid, is refused, even though request.user is staff."""
        from django.test import RequestFactory
        rf = RequestFactory()
        staff = get_user_model().objects.create_user("usa_staff", password="x", is_staff=True)
        admin_id = {"u": "stefan", "uid": 1, "staff": True, "mode": "admin"}
        for identity, ok in ((admin_id, True),
                             ({**admin_id, "mode": "guest"}, False),
                             ({**admin_id, "staff": "yes"}, False),
                             ({k: v for k, v in admin_id.items() if k != "uid"}, False),
                             ({}, False)):
            for view, req in ((usa.usa_status, rf.get("/x")),
                              (usa.usa_set, rf.post("/x", json.dumps(self.body()), content_type="application/json"))):
                req.user = staff
                req.bdh_identity = identity
                req._dont_enforce_csrf_checks = True
                with self.subTest(identity=identity, view=view.__name__):
                    self.assertEqual(usa.admin(req), ok)
                    if not ok:
                        r = view(req)
                        self.assertEqual(r.status_code, 403)
                        self.assertEqual(json.loads(r.content)["error"], "admin_only")
        self.assertEqual(self.hub.calls, [])
        self.assertEqual(self.hub.status_calls, 0)

    def test_methods(self):
        self.admin()
        self.assertEqual(self.client.post(reverse("device_control_usa")).status_code, 405)
        self.assertEqual(self.client.get(reverse("device_control_usa_set")).status_code, 405)

    def test_set_takes_only_this_apps_tv_keys(self):
        """Anything but one of this app's TV keys is refused before the hub is asked: a MAC, a name,
        a key with a space, a list, an object, a number."""
        self.admin()
        for tv in ("aa:bb:cc:dd:ee:ff", "bc:8f:7e:00:00:01", "Office", "office ", "kitchen", "",
                   ["office"], {"key": "office"}, None, 1, "office,master_bedroom"):
            r = self.post(self.body(tv=tv))
            self.assertEqual(r.status_code, 400, tv)
            self.assertEqual(r.json()["error"], "invalid", tv)
        for on in ("true", 1, 0, None, "on"):
            r = self.post(self.body(on=on))
            self.assertEqual(r.status_code, 400, on)
        r = self.post(self.body(on=_DROP))
        self.assertEqual(r.status_code, 400)
        for raw in (b"not json", b"[1]", b'"office"'):
            r = self.client.post(reverse("device_control_usa_set"), raw, content_type="application/json")
            self.assertEqual(r.status_code, 400, raw)
        self.assertEqual(self.hub.calls, [])

    def test_nothing_address_like_reaches_the_hub(self):
        """Extra fields (a MAC, a client id, another route) are never forwarded: the hub gets exactly
        route, tv, on, the ticket, the visitor id and the request id."""
        self.admin()
        r = self.post(self.body(mac="aa:bb:cc:dd:ee:ff", client_mac="aa:bb:cc:dd:ee:ff",
                                route="other", route_id="abc", target_devices=[{"type": "CLIENT"}]))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(len(self.hub.calls), 1)
        call = self.hub.calls[0]
        self.assertEqual(set(call), {"route", "tv", "on", "ticket", "vid", "request_id"})
        self.assertEqual((call["route"], call["tv"], call["on"]), (ROUTE, "office", True))

    def test_ticket_is_required(self):
        self.admin()
        for t in (_DROP, "", "not-a-ticket", "bdhpt1.", 7, "bdhpt1." + "A" * 5000):
            r = self.post(self.body(bdh_ticket=t))
            self.assertEqual(r.status_code, 400, t)
            self.assertEqual(r.json()["error"], "bad_ticket", t)
        self.assertEqual(self.hub.calls, [])

    def test_request_id_is_required(self):
        self.admin()
        for rid in (_DROP, "", "x" * 65, 5):
            r = self.post(self.body(request_id=rid))
            self.assertEqual(r.status_code, 400, rid)
            self.assertEqual(r.json()["error"], "invalid")
        self.assertEqual(self.hub.calls, [])

    def test_an_admins_change_goes_to_the_hub_with_the_ticket(self):
        self.admin()
        r = self.post(self.body())
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"ok": True, "result": "confirmed", "seq": 1})
        call = self.hub.calls[0]
        self.assertEqual(call["ticket"], TICKET)
        self.assertEqual(call["request_id"], "req-1")
        # Again: unchanged, not a second write.
        r = self.post(self.body(request_id="req-2"))
        self.assertEqual(r.json()["result"], "unchanged")

    def test_a_network_tv_cant_be_changed(self):
        self.admin()
        for tv in ("living_room", "games_room"):
            r = self.post(self.body(tv=tv))
            self.assertEqual(r.status_code, 400)
            self.assertEqual(r.json()["error"], "invalid")

    def test_refusals_map_to_a_status_and_words(self):
        self.admin()
        for code in ("bad_ticket", "forbidden", "authority_changed", "config_changed", "busy", "route_invalid",
                     "stopped", "not_configured", "unifi_error", "invalid", "admin_only", "something_new"):
            self.hub.refuse = code
            r = self.post(self.body())
            self.assertEqual(r.status_code, usa.HTTP.get(code, 409), code)
            d = r.json()
            self.assertEqual((d["ok"], d["error"]), (False, code))
            self.assertEqual(d["message"], usa.MESSAGES.get(code, usa.DEFAULT_MESSAGE))
        self.assertNotIn("something_new", usa.MESSAGES)

    def test_unconfirmed_is_passed_through(self):
        """Never retried here: the page reads the status again."""
        self.admin()
        self.hub.unconfirmed = True
        r = self.post(self.body())
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"ok": True, "result": "unconfirmed", "seq": None})
        self.assertEqual(len(self.hub.calls), 1)

    def test_status_is_only_the_public_fields(self):
        self.admin()
        self.hub.extra = {"route_id": "65f0c0ffee", "macs": ["aa:bb:cc:dd:ee:ff"]}
        self.hub.tvs[ROUTE][1]["mac"] = "aa:bb:cc:dd:ee:ff"
        self.hub.tvs[ROUTE][1]["client_id"] = "c1"
        r = self.client.get(reverse("device_control_usa"))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Cache-Control"], "no-store")
        d = r.json()
        self.assertEqual(set(d), {"ok", "seq", "route_state", "tunnel", "stop_state", "tvs"})
        self.assertEqual([set(tv) for tv in d["tvs"]], [{"key", "label", "mode", "state"}] * 5)
        self.assertNotIn("aa:bb", r.content.decode())

    def test_a_stop_is_passed_through(self):
        """"Turn all TVs off and stop": the page needs stop_state to tell "stopped, route off" from
        "stopping, not confirmed yet"."""
        self.admin()
        for stop_state in ("disabled", "stopping"):
            self.hub.route_state = "stopped"
            self.hub.stop_state = stop_state
            d = self.client.get(reverse("device_control_usa")).json()
            self.assertEqual((d["route_state"], d["stop_state"]), ("stopped", stop_state))
        self.hub.refuse = "stopped"
        r = self.post(self.body())
        self.assertEqual((r.status_code, r.json()["error"]), (409, "stopped"))

    def test_status_error_is_a_502(self):
        self.admin()

        class Down(Backend):
            def status(self, payload):
                raise nr.RouteError("unavailable")

        install(self, Down(tvs()))
        r = self.client.get(reverse("device_control_usa"))
        self.assertEqual(r.status_code, 502)
        self.assertEqual(r.json()["error"], "unavailable")

    def test_tv_keys_are_the_hubs(self):
        """The keys in the hub's sites/sunpeaks/site.toml [network_routes.tvs_via_usa]."""
        self.assertEqual(USA_TV_KEYS, {"office", "master_bedroom", "basement_master", "living_room", "games_room"})
        self.assertEqual(usa_tv_key("Games Room"), "games_room")
        self.assertEqual(len(USA_TV_KEYS), len(TV_DEVICES))

    def test_permission_is_declared_literally(self):
        from .plugin import spec
        self.assertIn(nr.permission(ROUTE), spec.permissions)
        self.assertEqual(nr.permission(ROUTE), "unifi.route:tvs_via_usa")

    def test_only_admins_get_the_usa_cards(self):
        r = self.client.get(reverse("device_control"))
        self.assertNotContains(r, "usa-config")
        self.assertNotContains(r, 'class="dc-card dc-usa"')
        self.client.force_login(get_user_model().objects.create_user("guest", password="x"))
        r = self.client.get(reverse("device_control"))
        self.assertNotContains(r, "usa-config")
        self.assertNotContains(r, "device_control/usa.js")
        self.client.logout()
        self.admin()
        r = self.client.get(reverse("device_control"))
        html = r.content.decode()
        self.assertEqual(html.count('class="dc-card dc-usa"'), len(TV_DEVICES))
        self.assertIn('id="usa-config"', html)
        self.assertIn('id="usa-banner"', html)
        self.assertIn('data-usa-tv="games-room"', html)


_DROP = object()


@tag("selenium")
class UsaBrowserTests(StaticLiveServerTestCase):
    """The admin's TVs tab in Chrome at the wall screen and on a phone."""

    WIDTHS = ((1920, 1080), (390, 844))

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
        self.hub = install(self)
        states = {eid: {"state": "on", "attributes": {}} for eid in get_all_entity_ids()}
        p = patch("device_control.views.get_entity_states", return_value=states)
        p.start()
        self.addCleanup(p.stop)
        user = get_user_model().objects.create_user("usa_admin", password="x", is_staff=True)
        self.client.force_login(user)
        sid = self.client.cookies[django_settings.SESSION_COOKIE_NAME].value
        self.browser.get(self.live_server_url + "/static/device_control/usa.js")
        self.browser.add_cookie({"name": django_settings.SESSION_COOKIE_NAME, "value": sid, "path": "/"})
        self.addCleanup(self.browser.execute_cdp_cmd, "Emulation.clearDeviceMetricsOverride", {})

    def open(self, width, height):
        from selenium.webdriver.support.ui import WebDriverWait
        b = self.browser
        b.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
            "width": width, "height": height, "deviceScaleFactor": 1, "mobile": width < 600})
        if os.environ.get("DC_SLOW"):  # a slow CI runner, to flush out timing assumptions
            b.execute_cdp_cmd("Emulation.setCPUThrottlingRate", {"rate": int(os.environ["DC_SLOW"])})
        b.get(self.live_server_url + reverse("device_control"))
        # The page's own readiness signal (its first status result, good or failed); 15 s is a cap.
        b.set_script_timeout(15)
        try:
            b.execute_async_script("""
                const done = arguments[arguments.length - 1];
                (function wait() {
                  if (window.dcUsa) window.dcUsa.ready.then(() => done(true));
                  else setTimeout(wait, 20);
                })();""")
        except Exception:
            raise AssertionError("no first status: " + json.dumps(b.execute_script("""
                const nav = performance.getEntriesByType('navigation')[0] || {};
                return {ready: document.readyState, dcUsa: !!window.dcUsa, now: performance.now(),
                        dcl: nav.domContentLoadedEventEnd, load: nav.loadEventEnd,
                        res: performance.getEntriesByType('resource').map(e => [e.name.replace(location.origin, ''),
                             Math.round(e.startTime), Math.round(e.responseEnd)])};"""))) from None
        # A stand-in for the hub shell's ticket mint (the page isn't framed here).
        b.execute_script("""
            window.__tickets = [];
            window.__toasts = [];
            window.bdh = window.bdh || {};
            // The hub draws toasts (bdh.toast); record them instead.
            window.bdh.toast = function (m, level) { window.__toasts.push([m, level]); return true; };
            window.bdh.actionTicket = function (req) {
                window.__tickets.push(req);
                return Promise.resolve({ticket: 'bdhpt1.TEST', request_id: req.request_id});
            };""")
        b.execute_script("document.querySelector('.dc-tab[data-tab=\"tvs\"]').click()")
        WebDriverWait(b, 10).until(lambda d: d.execute_script(
            "return getComputedStyle(document.getElementById('content-tvs')).display !== 'none'"))
        # The tab fades in; until it has, Selenium sees its text as hidden ('') on a slow runner.
        self.settle()
        return b

    def card(self, key):
        return self.browser.find_element("css selector", f'.dc-usa[data-usa-tv="{key.replace("_", "-")}"]')

    def wait_state(self, key, state, timeout=10):
        from selenium.webdriver.support.ui import WebDriverWait
        WebDriverWait(self.browser, timeout).until(
            lambda d: self.card(key).get_attribute("data-usa-state") == state,
            f"{key} never became {state} (is {self.card(key).get_attribute('data-usa-state')})")

    def note(self, key):
        return self.card(key).find_element("css selector", "[data-usa-note]").text

    def label(self, key):
        return self.card(key).find_element("css selector", "[data-usa-label]").get_attribute("textContent").strip()

    def toggle_top(self, key):
        """Where the switch sits in its card, and the card's height (the page itself may scroll)."""
        return self.browser.execute_script(
            "const c = arguments[0].getBoundingClientRect(), t = arguments[0].querySelector('.dc-toggle').getBoundingClientRect();"
            "return [t.top - c.top, c.height]", self.card(key))

    def assert_neutral(self, key):
        """"Not confirmed" looks like neither on nor off: no on colour, no warning, switch unchecked
        (the track draws the knob in the middle), no On/Off label."""
        card = self.card(key)
        classes = card.get_attribute("class").split()
        self.assertNotIn("usa-on", classes)
        self.assertNotIn("is-warn", classes)
        self.assertFalse(card.find_element("css selector", "[data-usa-input]").is_selected())
        self.assertEqual(self.label(key), "")
        self.assertEqual(self.note(key), "Not confirmed. Tap Check.")

    def settle(self):
        """Let the tiles' fade-in finish, so a screenshot doesn't catch them half drawn."""
        from selenium.webdriver.support.ui import WebDriverWait
        try:
            WebDriverWait(self.browser, 3).until(lambda d: d.execute_script(
                "return document.getAnimations().every(a => a.playState !== 'running' || a.effect.getTiming().iterations === Infinity)"))
        except Exception:
            pass

    def to_top(self):
        """Scroll the page and every scrolling box in it back to the top (the tabs scroll inside the page)."""
        self.browser.execute_script(
            "window.scrollTo(0, 0); document.querySelectorAll('*').forEach(e => { if (e.scrollTop) e.scrollTop = 0; })")

    def shot(self, name, width, height, key="master_bedroom"):
        out = os.environ.get("DC_SHOTS")
        if not out:
            return
        os.makedirs(out, exist_ok=True)
        b = self.browser
        b.execute_script("arguments[0].scrollIntoView({block: 'center'})", self.card(key))
        self.settle()
        b.save_screenshot(os.path.join(out, f"usa-{name}-{width}.png"))

    def assert_fits(self, width):
        b = self.browser
        over = b.execute_script("return document.documentElement.scrollWidth - innerWidth")
        self.assertLessEqual(over, 0, f"{width}: page scrolls sideways by {over}px")
        bad = b.execute_script("""
            const out = [];
            document.querySelectorAll('.dc-usa').forEach(c => {
              const r = c.getBoundingClientRect();
              c.querySelectorAll('*').forEach(e => {
                const q = e.getBoundingClientRect();
                if (q.width && (q.right > r.right + 0.5 || q.left < r.left - 0.5)) out.push(c.dataset.usaTv + ' ' + e.className);
              });
            });
            return out;""")
        self.assertEqual(bad, [], f"{width}: sticks out of its card")
        # Touch targets: the switch's hit area (::before) and the Check button are 48 px tall.
        sizes = b.execute_script("""
            const c = document.querySelector('.dc-usa[data-usa-tv="office"]');
            const t = c.querySelector('.dc-toggle'), r = t.getBoundingClientRect();
            const cs = getComputedStyle(t, '::before');
            return {h: r.height - parseFloat(cs.top) - parseFloat(cs.bottom),
                    w: r.width - parseFloat(cs.left) - parseFloat(cs.right)};""")
        self.assertGreaterEqual(sizes["h"], 48, sizes)
        self.assertGreaterEqual(sizes["w"], 48, sizes)

    def test_states_at_the_wall_and_on_a_phone(self):
        for width, height in self.WIDTHS:
            with self.subTest(width=width):
                nr.set_backend(Backend(tvs()))
                self.hub = nr.backend()
                b = self.open(width, height)
                self.wait_state("master_bedroom", "off")
                self.assertEqual(self.note("master_bedroom"), "Off. Local internet.")
                self.assertEqual(self.label("master_bedroom"), "Off")
                # Network TVs: read-only, no switch.
                self.wait_state("living_room", "network")
                self.assertEqual(self.note("living_room"), "Via USA (network)")
                self.assertFalse(self.card("living_room").find_element("css selector", "[data-usa-toggle]").is_displayed())
                self.assert_fits(width)
                self.shot("off", width, height)

                # Toggle on: pending, then the hub's read-back, then on with the restart hint.
                b.execute_script("window.__hold = new Promise(r => window.__release = r);"
                                 "const f = window.bdh.actionTicket; window.bdh.actionTicket = q => window.__hold.then(() => f(q));")
                self.card("master_bedroom").find_element("css selector", ".dc-toggle").click()
                self.wait_state("master_bedroom", "pending")
                self.assertEqual(self.note("master_bedroom"), "Turning on\u2026")
                self.assertEqual(self.card("master_bedroom").find_element("css selector", "[data-usa-input]").get_attribute("disabled"),
                                 "true", "locked while pending")
                self.shot("pending", width, height)
                b.execute_script("window.__release()")
                self.wait_state("master_bedroom", "on")
                self.assertEqual(self.note("master_bedroom"), "On. Restart streaming apps.")
                self.assertEqual(self.label("master_bedroom"), "On")
                self.assertEqual(self.hub.calls[-1]["tv"], "master_bedroom")
                self.assertIs(self.hub.calls[-1]["on"], True)
                tickets = b.execute_script("return window.__tickets")
                self.assertEqual(tickets[-1]["op"], "network_routes.set")
                self.assertEqual(tickets[-1]["args"], {"route": ROUTE, "tv": "master_bedroom", "on": True})
                self.assertIn("usa-on", self.card("master_bedroom").get_attribute("class"))
                self.assertNotIn("is-on", self.card("master_bedroom").get_attribute("class").split())
                self.assert_fits(width)
                self.shot("on", width, height)

    def test_unconfirmed_then_check(self):
        self.hub.unconfirmed = True
        self.open(1920, 1080)
        self.wait_state("office", "off")
        top = self.toggle_top("office")
        self.card("office").find_element("css selector", ".dc-toggle").click()
        self.wait_state("office", "unconfirmed")
        self.assert_neutral("office")
        self.assertEqual(self.toggle_top("office"), top, "the switch moved when the note changed")
        check = self.card("office").find_element("css selector", "[data-usa-check]")
        self.assertTrue(check.is_displayed())
        self.assertGreaterEqual(check.size["height"], 48)
        self.assertEqual(len(self.hub.calls), 1)
        self.shot("unconfirmed", 1920, 1080, "office")
        # UniFi did take it after all: Check reads the status and it settles on, with the hint.
        self.hub.tvs[ROUTE][4]["state"] = "on"
        self.hub.seq += 1
        check.click()
        self.wait_state("office", "on")
        self.assertEqual(self.note("office"), "On. Restart streaming apps.")
        self.assertEqual(len(self.hub.calls), 1, "an unconfirmed change is never sent again")

    def test_check_gets_its_own_line_on_a_phone(self):
        self.hub.unconfirmed = True
        self.open(390, 844)
        self.wait_state("office", "off")
        self.card("office").find_element("css selector", ".dc-toggle").click()
        self.wait_state("office", "unconfirmed")
        self.assert_neutral("office")
        box = self.browser.execute_script("""
            const c = arguments[0], r = e => e.getBoundingClientRect();
            const k = r(c.querySelector('[data-usa-check]')), t = r(c.querySelector('.dc-toggle')),
                  n = r(c.querySelector('[data-usa-note]')), b = r(c.querySelector('.dc-card-body'));
            return {checkTop: k.top, checkH: k.height, checkW: k.width, toggleBottom: t.bottom,
                    noteBottom: n.bottom, bodyW: b.width};""", self.card("office"))
        self.assertGreaterEqual(box["checkTop"], max(box["toggleBottom"], box["noteBottom"]) - 0.5, box)
        self.assertGreaterEqual(box["checkH"], 48, box)
        self.assert_fits(390)

    def test_a_status_read_that_never_answers_is_a_failed_read_and_is_tried_again(self):
        """A status read that never answers (a stalled connection) mustn't leave the page with no
        state until the next poll: after ~8 s it counts as failed (ready resolves, the banner says
        so), and the first read is tried again within seconds, without a tab click or a Check."""
        b = self.browser
        hang = b.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": """
            (function () {
              const f = window.fetch, url = %s;
              let hung = false;
              window.fetch = function (u) {
                if (!hung && String(u).indexOf(url) !== -1) {
                  hung = true;
                  window.__hungAt = performance.now();
                  return new Promise(function () {});  // never answers, ignores the abort
                }
                return f.apply(this, arguments);
              };
            })();""" % json.dumps(reverse("device_control_usa"))})
        self.addCleanup(b.execute_cdp_cmd, "Page.removeScriptToEvaluateOnNewDocument",
                        {"identifier": hang["identifier"]})
        b.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
            "width": 1920, "height": 1080, "deviceScaleFactor": 1, "mobile": False})
        b.get(self.live_server_url + reverse("device_control"))
        b.set_script_timeout(15)
        first = b.execute_async_script("""
            const done = arguments[arguments.length - 1];
            window.dcUsa.ready.then(s => done({route: s.route_state, seq: s.seq,
                                                after: performance.now() - window.__hungAt}));""")
        self.assertEqual((first["route"], first["seq"]), ("error", None), first)
        self.assertGreaterEqual(first["after"], 7500, first)
        self.assertEqual(self.hub.status_calls, 0, "the hung read never reached the app")
        # The retry, on its own: no tab click, no Check.
        self.wait_state("office", "off", timeout=6)
        self.assertEqual(self.hub.status_calls, 1)
        self.assertEqual(b.execute_script("return dcUsa.state().last.route_state"), "ok")

    def test_a_lost_reply_to_a_set_is_unconfirmed_not_refused(self):
        """A set whose reply is lost (network error, a proxy's HTML 502, JSON that isn't an answer) may
        have reached UniFi, so it's "not confirmed", never put back as if nothing happened or sent again."""
        b = self.open(1920, 1080)
        for i, fake in enumerate((
                "Promise.reject(new TypeError('Failed to fetch'))",
                "Promise.resolve(new Response('<html>Bad Gateway</html>', {status: 502}))",
                "Promise.resolve(new Response('{\"nope\": 1}', {status: 200}))")):
            with self.subTest(fake=fake):
                key = ("office", "master_bedroom", "basement_master")[i]
                self.wait_state(key, "off")
                b.execute_script("""
                    const f = window.fetch, setUrl = arguments[1];
                    window.fetch = function (url, o) {
                      if (String(url).indexOf(setUrl) !== -1) { window.fetch = f; return %s; }
                      return f.apply(this, arguments);
                    };""" % fake, key, reverse("device_control_usa_set"))
                self.card(key).find_element("css selector", ".dc-toggle").click()
                self.wait_state(key, "unconfirmed")
                self.assert_neutral(key)
        self.assertEqual(self.hub.calls, [], "the fake fetch never reached the app")
        self.assertEqual(b.execute_script("return window.__toasts"), [])

    def test_a_failed_check_keeps_it_unconfirmed(self):
        """A status read that fails, or can't see the TV, says nothing about the write: it stays
        "not confirmed" until a read shows the TV on or off."""
        self.hub.unconfirmed = True
        b = self.open(1920, 1080)
        self.wait_state("office", "off")
        self.card("office").find_element("css selector", ".dc-toggle").click()
        self.wait_state("office", "unconfirmed")
        hub = self.hub

        class Down(Backend):
            def status(self, payload):
                raise nr.RouteError("unavailable")

        nr.set_backend(Down(tvs()))
        b.execute_script("return dcUsa.refresh()")
        from selenium.webdriver.support.ui import WebDriverWait
        WebDriverWait(b, 10).until(lambda d: d.find_element("id", "usa-banner").is_displayed())
        self.assertIn("Couldn\u2019t read the TV route", b.find_element("id", "usa-banner").text)
        self.wait_state("office", "unconfirmed")
        # UniFi unreachable: the hub answers, but the TV's state is unknown.
        nr.set_backend(hub)
        hub.route_state = "unreachable"
        hub.tvs[ROUTE][4]["state"] = "unknown"
        hub.seq += 1
        b.execute_script("return dcUsa.refresh()")
        WebDriverWait(b, 10).until(lambda d: "Can\u2019t reach UniFi" in d.find_element("id", "usa-banner").text)
        self.wait_state("office", "unconfirmed")
        self.assertEqual(b.execute_script("return window.__toasts"), [])
        hub.route_state = "ok"
        hub.tvs[ROUTE][4]["state"] = "on"
        hub.seq += 1
        self.card("office").find_element("css selector", "[data-usa-check]").click()
        self.wait_state("office", "on")
        self.assertEqual(len(hub.calls), 1)

    def test_a_stale_failed_read_is_dropped(self):
        """A read that started before the one shown is dropped, failures included: a slow error from
        before can't blank the banner's answer or the TVs."""
        b = self.open(1920, 1080)
        self.wait_state("office", "off")
        gen = b.execute_script("return dcUsa.state().fetchGen")
        self.assertTrue(b.execute_script(
            "return dcUsa.apply({seq: 50, route_state: 'ok', tunnel: 'connected', tvs: arguments[0]}, arguments[1])",
            tvs(office={"state": "on"})[ROUTE], gen + 10))
        self.wait_state("office", "on")
        self.assertFalse(b.execute_script(
            "return dcUsa.apply({route_state: 'error', tunnel: 'unknown', tvs: [], seq: null}, arguments[0])", gen + 9))
        self.wait_state("office", "on")
        self.assertTrue(b.find_element("id", "usa-banner").get_attribute("hidden"))

    def test_the_banner_links_to_settings_inside_the_hub(self):
        self.hub.route_state = "invalid"
        b = self.open(1920, 1080)
        self.wait_state("office", "off")
        banner = b.find_element("id", "usa-banner")
        self.assertTrue(banner.find_element("css selector", ".fa-triangle-exclamation").is_displayed())
        # Not in the hub's shell (this test): bold text, nothing to click.
        self.assertEqual(banner.find_element("css selector", "b").get_attribute("textContent"), "Settings\u00a0\u2192 Network\u00a0routes")
        self.assertEqual(banner.find_elements("css selector", "a"), [])
        # In the shell: a link the SDK's embed.js hands to the hub (data-bdh-nav).
        b.execute_script("window.bdh.embedded = true; return dcUsa.refresh()")
        from selenium.webdriver.support.ui import WebDriverWait
        WebDriverWait(b, 10).until(lambda d: banner.find_elements("css selector", "a[data-bdh-nav]"))
        link = banner.find_element("css selector", "a[data-bdh-nav]")
        self.assertEqual(link.get_attribute("data-bdh-nav"), "netroutes_settings")
        self.assertEqual(link.get_attribute("textContent"), "Settings\u00a0\u2192 Network\u00a0routes")
        colour = b.execute_script("return getComputedStyle(arguments[0]).backgroundColor", banner)
        self.assertNotIn(colour, ("rgba(0, 0, 0, 0)", "transparent"))

    def test_stopped_and_stopping(self):
        self.hub.route_state = "stopped"
        self.hub.stop_state = "disabled"
        b = self.open(1920, 1080)
        self.wait_state("office", "off")
        banner = b.find_element("id", "usa-banner")
        self.assertIn("Changes are stopped and the TV route is off", banner.text)
        self.assertTrue(self.card("office").find_element("css selector", "[data-usa-input]").get_attribute("disabled"))
        self.shot("stopped", 1920, 1080, "office")
        self.open(390, 844)
        self.wait_state("office", "off")
        self.assert_fits(390)
        self.shot("stopped", 390, 844, "office")
        out = os.environ.get("DC_SHOTS")
        if out:  # the banner, from the top of the tab
            self.to_top()
            self.settle()
            b.save_screenshot(os.path.join(out, "usa-stopped-top-390.png"))
        self.hub.stop_state = None  # interrupted: the hub says "stopping"
        self.hub.seq += 1
        b.execute_script("return dcUsa.refresh()")
        from selenium.webdriver.support.ui import WebDriverWait
        WebDriverWait(b, 10).until(lambda d: "hasn\u2019t confirmed" in d.find_element("id", "usa-banner").text)
        self.assertEqual(b.find_element("id", "usa-banner").get_attribute("data-usa-route"), "stopping")
        # Round 3 item 4: a stored "stopped" record but a fresh read that shows the route on. The hub
        # answers "unconfirmed", and the page never calls that off.
        self.hub.stop_state = "disabled"
        self.hub.seq += 1
        b.execute_script("return dcUsa.refresh()")
        WebDriverWait(b, 10).until(lambda d: d.find_element("id", "usa-banner").get_attribute("data-usa-route") == "stopped")
        self.hub.stop_state = "unconfirmed"
        self.hub.seq += 1
        b.execute_script("return dcUsa.refresh()")
        WebDriverWait(b, 10).until(lambda d: "hasn\u2019t confirmed" in d.find_element("id", "usa-banner").text)
        self.assertNotIn("route is off", b.find_element("id", "usa-banner").text)

    def test_fixed_tvs_keep_the_tunnel_warning_whatever_the_tv_route_does(self):
        """CR3-5: the TV route stopped (or changed in UniFi) and the tunnel down: the fixed TVs' notes and the
        banner still say the tunnel is down; the route's own message doesn't replace it."""
        self.hub.route_state = "stopped"
        self.hub.stop_state = "disabled"
        self.hub.tunnel = "down"
        for width, height in self.WIDTHS:
            with self.subTest(width=width):
                b = self.open(width, height)
                self.wait_state("living_room", "network")
                for key in ("living_room", "games_room"):
                    self.assertEqual(self.note(key), "Via USA (network), but the tunnel is down.")
                    self.assertIn("is-warn", self.card(key).get_attribute("class").split())
                banner = b.find_element("id", "usa-banner")
                self.assertIn("Changes are stopped and the TV route is off", banner.text)
                self.assertIn("The tunnel to Mercer Island is down", banner.text)
                self.assertEqual(banner.get_attribute("data-usa-tunnel"), "down")
                self.assert_fits(width)
                self.shot("stopped-tunnel-down", width, height, "living_room")
        # The VLAN route itself unknown (the hub can't vouch for it): no USA claim, tunnel or not.
        self.hub.tvs = tvs(living_room={"state": "unknown"}, games_room={"state": "unknown"})
        self.hub.seq += 1
        b.execute_script("return dcUsa.refresh()")
        from selenium.webdriver.support.ui import WebDriverWait
        WebDriverWait(b, 10).until(lambda d: self.note("living_room") == "Unknown")

    def test_guests_see_no_usa_cards(self):
        """The guest view of the TVs tab: no switches, no banner, no usa.js, and the hub isn't asked."""
        from selenium.webdriver.support.ui import WebDriverWait
        b = self.browser
        self.client.logout()
        self.client.force_login(get_user_model().objects.create_user("usa_guest", password="x"))
        b.delete_all_cookies()
        b.add_cookie({"name": django_settings.SESSION_COOKIE_NAME,
                      "value": self.client.cookies[django_settings.SESSION_COOKIE_NAME].value, "path": "/"})
        for width, height in self.WIDTHS:
            b.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": 1, "mobile": width < 600})
            b.get(self.live_server_url + reverse("device_control"))
            b.execute_script("document.querySelector('.dc-tab[data-tab=\"tvs\"]').click()")
            WebDriverWait(b, 10).until(lambda d: d.execute_script(
                "return getComputedStyle(document.getElementById('content-tvs')).display !== 'none'"))
            self.assertEqual(b.find_elements("css selector", ".dc-usa, #usa-banner, #usa-config"), [])
            self.assertFalse(b.execute_script("return !!window.dcUsa"))
            out = os.environ.get("DC_SHOTS")
            if out:
                os.makedirs(out, exist_ok=True)
                self.settle()
                b.save_screenshot(os.path.join(out, f"usa-guest-{width}.png"))
        self.assertEqual(self.hub.status_calls, 0)

    def test_unconfirmed_that_didnt_land_goes_back_with_a_toast(self):
        self.hub.unconfirmed = True
        b = self.open(390, 844)
        self.wait_state("office", "off")
        self.card("office").find_element("css selector", ".dc-toggle").click()
        self.wait_state("office", "unconfirmed")
        self.shot("unconfirmed", 390, 844, "office")
        self.card("office").find_element("css selector", "[data-usa-check]").click()
        self.wait_state("office", "off")
        toasts = b.execute_script("return window.__toasts")
        self.assertEqual(toasts, [["Office TV: UniFi doesn\u2019t show the change. Try again.", "warning"]])

    def test_a_refusal_puts_it_back_and_says_why(self):
        self.hub.refuse = "busy"
        b = self.open(1920, 1080)
        self.wait_state("office", "off")
        self.card("office").find_element("css selector", ".dc-toggle").click()
        self.wait_state("office", "off")
        from selenium.webdriver.support.ui import WebDriverWait
        WebDriverWait(b, 5).until(lambda d: d.execute_script("return window.__toasts.length"))
        self.assertEqual(b.execute_script("return window.__toasts"),
                         [["Office TV: Another change is in progress. Try again in a moment.", "warning"]])
        self.assertFalse(self.card("office").find_element("css selector", "[data-usa-input]").is_selected())

    def test_an_older_status_cant_flip_it_back(self):
        """CR3-3: a real status read, answered by the hub before a confirmed write and delivered after it,
        is rejected by the page: by the read order, and by the hub's own seq even when it arrives as the
        newest read. No made-up seq values: both come from the hub."""
        from selenium.webdriver.support.ui import WebDriverWait
        b = self.open(1920, 1080)
        self.wait_state("office", "off")
        # Hold the body of the next status read in the page, after the hub has answered it.
        b.execute_script("""
            const f = window.fetch;
            window.__held = null;
            window.fetch = function (url, opts) {
                const p = f.apply(this, arguments);
                if (!String(url).split('?')[0].endsWith('/api/usa/') || window.__held) return p;
                window.__held = {};
                return p.then(r => r.clone().json().then(body => {
                    window.__held.body = body;
                    return new Promise(res => { window.__held.release = () => res(r); });
                }));
            };""")
        calls = self.hub.status_calls
        b.execute_script("dcUsa.refresh()")
        WebDriverWait(b, 10).until(lambda d: d.execute_script("return !!(window.__held && window.__held.body)"))
        self.assertEqual(self.hub.status_calls, calls + 1)  # the hub answered it, before the write
        held = b.execute_script("return window.__held.body")
        self.assertEqual({t["key"]: t["state"] for t in held["tvs"]}["office"], "off")
        # Now the write, confirmed, and the read after it.
        self.card("office").find_element("css selector", ".dc-toggle").click()
        self.wait_state("office", "on")
        shown = b.execute_script("return dcUsa.state().minSeq")
        self.assertGreater(shown, held["seq"], "the hub's seq moved on with the write")
        # The held read lands late: dropped.
        b.execute_script("window.__held.release()")
        b.execute_script("return new Promise(r => setTimeout(r, 300))")
        self.wait_state("office", "on")
        # Even as the newest read, the hub's older seq can't flip it back.
        gen = b.execute_script("return dcUsa.state().fetchGen")
        self.assertFalse(b.execute_script("return dcUsa.apply(arguments[0], arguments[1])", held, gen + 100))
        self.wait_state("office", "on")
        self.assertEqual(self.note("office"), "On. Restart streaming apps.")

    def test_tunnel_down_and_route_invalid(self):
        self.hub.tunnel = "down"
        self.hub.tvs = tvs(office={"state": "on"})
        b = self.open(1920, 1080)
        self.wait_state("office", "on")
        banner = b.find_element("id", "usa-banner")
        from selenium.common.exceptions import TimeoutException
        from selenium.webdriver.support.ui import WebDriverWait
        try:
            WebDriverWait(b, 10).until(lambda d: banner.is_displayed())
        except TimeoutException:
            self.fail("banner hidden; last status: %r, banner: %r" % (
                b.execute_script("return dcUsa.state().last"),
                b.execute_script("const e = document.getElementById('usa-banner');"
                                 "return [e.hidden, e.textContent, getComputedStyle(e).display, e.getBoundingClientRect().height]")))
        self.assertIn("may fall back to the local internet", banner.text)
        self.assertEqual(self.note("office"), "On, but the tunnel is down.")
        self.shot("tunnel-down", 1920, 1080, "office")
        b = self.open(390, 844)
        self.wait_state("office", "on")
        self.assertEqual(self.note("office"), "On, but the tunnel is down.")
        self.assert_fits(390)
        self.shot("tunnel-down", 390, 844, "office")
        banner = b.find_element("id", "usa-banner")
        # The TV route changed in UniFi, and the network's own route with it: what the hub really sends
        # then (netroutes core._tvs): every TV "unknown", the fixed ones included (never "off").
        self.hub.tunnel = "connected"
        self.hub.route_state = "invalid"
        self.hub.tvs = tvs(**{k: {"state": "unknown"} for k in
                              ("living_room", "games_room", "office", "master_bedroom", "basement_master")})
        self.hub.seq += 1
        b.execute_script("return dcUsa.refresh()")
        self.wait_state("office", "unknown")
        self.assertIn("changed in UniFi", banner.text)
        self.assertTrue(self.card("office").find_element("css selector", "[data-usa-input]").get_attribute("disabled"))
        self.assertEqual(self.note("living_room"), "Unknown")
        self.assertNotIn("Via USA", self.note("living_room"))
        self.assert_fits(1920)
        self.shot("route-invalid", 1920, 1080, "living_room")
        for width, height in ((390, 844),):
            b = self.open(width, height)
            self.wait_state("office", "unknown")
            self.assert_fits(width)
            self.shot("route-invalid", width, height, "living_room")
            # From the top of the TVs tab: the banner, then the TVs' own plug tiles, which a paused
            # route must not dim (only the USA switches are locked).
            self.to_top()
            from selenium.webdriver.support.ui import WebDriverWait
            dim_js = """
                return Array.from(document.querySelectorAll('#content-tvs .dc-card:not(.dc-usa)'))
                  .filter(c => parseFloat(getComputedStyle(c).opacity) < 1 || c.matches(':disabled, .pending'))
                  .map(c => c.className);"""
            try:  # past the tiles' fade-in
                WebDriverWait(b, 3).until(lambda d: d.execute_script(dim_js) == [])
            except Exception:
                pass
            dim = b.execute_script(dim_js)
            self.assertEqual(dim, [], "plug tiles dimmed while the route is invalid")
            out = os.environ.get("DC_SHOTS")
            self.assertGreaterEqual(b.execute_script("return document.getElementById('usa-banner').getBoundingClientRect().top"), 62,
                                    "the banner is under the navbar")
            if out:
                self.settle()
                b.save_screenshot(os.path.join(out, f"usa-route-invalid-top-{width}.png"))
        self.assertIn("fa-triangle-exclamation", b.find_element("id", "usa-banner").get_attribute("innerHTML"))

    def test_widths_in_between(self):
        self.hub.tvs = tvs(office={"state": "on"}, basement_master={"mode": "unmapped", "state": "unknown"})
        for width, height in ((1680, 1050), (1440, 900), (1280, 800), (1024, 768), (601, 900)):
            with self.subTest(width=width):
                self.open(width, height)
                self.wait_state("office", "on")
                self.wait_state("basement_master", "unmapped")
                self.assert_fits(width)
                self.shot("mixed", width, height)
