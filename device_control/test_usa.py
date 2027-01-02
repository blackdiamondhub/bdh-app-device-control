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
        self.assertEqual(set(d), {"ok", "seq", "route_state", "tunnel", "tvs"})
        self.assertEqual([set(tv) for tv in d["tvs"]], [{"key", "label", "mode", "state"}] * 5)
        self.assertNotIn("aa:bb", r.content.decode())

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
        b.get(self.live_server_url + reverse("device_control"))
        WebDriverWait(b, 15).until(lambda d: d.execute_script(
            "return !!window.dcUsa && !!window.dcUsa.state().last"))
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

    def shot(self, name, width, height, key="master_bedroom"):
        out = os.environ.get("DC_SHOTS")
        if not out:
            return
        os.makedirs(out, exist_ok=True)
        b = self.browser
        b.execute_script("arguments[0].scrollIntoView({block: 'center'})", self.card(key))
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
                self.assertEqual(self.note("master_bedroom"), "Switching to USA\u2026")
                self.assertEqual(self.card("master_bedroom").find_element("css selector", "[data-usa-input]").get_attribute("disabled"),
                                 "true", "locked while pending")
                self.shot("pending", width, height)
                b.execute_script("window.__release()")
                self.wait_state("master_bedroom", "on")
                self.assertEqual(self.note("master_bedroom"), "On. Restart streaming apps on this TV.")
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
        self.card("office").find_element("css selector", ".dc-toggle").click()
        self.wait_state("office", "unconfirmed")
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
        self.assertIn("Restart streaming apps", self.note("office"))
        self.assertEqual(len(self.hub.calls), 1, "an unconfirmed change is never sent again")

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
        b = self.open(1920, 1080)
        self.wait_state("office", "off")
        rows = tvs(office={"state": "on"})[ROUTE]
        old = tvs()[ROUTE]
        self.assertTrue(b.execute_script("return dcUsa.apply({seq: 5, route_state: 'ok', tunnel: 'connected', tvs: arguments[0]}, 99)", rows))
        self.wait_state("office", "on")
        self.assertFalse(b.execute_script("return dcUsa.apply({seq: 4, route_state: 'ok', tunnel: 'connected', tvs: arguments[0]}, 100)", old))
        self.wait_state("office", "on")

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
        # The network's own route off: the network TVs say so instead of claiming USA.
        self.hub.tunnel = "connected"
        self.hub.route_state = "invalid"
        self.hub.tvs = tvs(living_room={"state": "off"})
        b.execute_script("return dcUsa.refresh()")
        self.wait_state("office", "off")
        self.assertIn("changed in UniFi", banner.text)
        self.assertTrue(self.card("office").find_element("css selector", "[data-usa-input]").get_attribute("disabled"))
        self.assertEqual(self.note("living_room"), "Local internet (the network\u2019s USA route is off)")
        self.assert_fits(1920)
        self.shot("route-invalid", 1920, 1080, "living_room")
        for width, height in ((390, 844),):
            self.open(width, height)
            self.wait_state("office", "off")
            self.assert_fits(width)
            self.shot("route-invalid", width, height, "living_room")

    def test_widths_in_between(self):
        self.hub.tvs = tvs(office={"state": "on"}, basement_master={"mode": "unmapped", "state": "unknown"})
        for width, height in ((1680, 1050), (1440, 900), (1280, 800), (1024, 768), (601, 900)):
            with self.subTest(width=width):
                self.open(width, height)
                self.wait_state("office", "on")
                self.wait_state("basement_master", "unmapped")
                self.assert_fits(width)
                self.shot("mixed", width, height)
