"""
Tests for the device_control app.
"""

import json
import os
from unittest.mock import patch, MagicMock
from django.test import TestCase, RequestFactory, override_settings, tag
from django.urls import NoReverseMatch, reverse
from django.contrib.staticfiles.testing import StaticLiveServerTestCase

from .device_config import TABS, get_all_entity_ids
from .ha_client import get_entity_state, get_entity_states, call_service
from . import views

# The FILTERABLE_TABS set must stay in sync with the JS in the template.
FILTERABLE_TABS = {"lights", "shades"}


class DeviceConfigTests(TestCase):
    """Tests for device_config.py."""

    def test_tabs_not_empty(self):
        self.assertTrue(len(TABS) > 0)

    def test_each_tab_has_required_keys(self):
        for tab in TABS:
            self.assertIn("key", tab)
            self.assertIn("label", tab)
            self.assertIn("icon", tab)
            self.assertIn("devices", tab)

    def test_sonos_tiles_use_the_tvs_power_icon(self):
        """The Sonos tab only switches PDU outlets, so its tiles show the TVs tiles' power
        icon; like the TVs tab, the tab strip keeps an icon for what is in it (#81)."""
        tabs = {tab["key"]: tab for tab in TABS}
        tv_icons = {dev["icon"] for devs in tabs["tvs"]["devices"].values() for dev in devs}
        self.assertEqual(len(tv_icons), 1, tv_icons)
        power_icon = tv_icons.pop()
        self.assertEqual(tabs["tvs"]["icon"], "fa-tv")
        self.assertEqual(tabs["sonos"]["icon"], "fa-music")
        for devs in tabs["sonos"]["devices"].values():
            for dev in devs:
                self.assertTrue(dev["entity_id"].startswith("switch.pdu_"), dev["entity_id"])
                self.assertEqual(dev["icon"], power_icon, dev["entity_id"])

    def test_get_all_entity_ids_returns_set(self):
        ids = get_all_entity_ids()
        self.assertIsInstance(ids, set)
        self.assertTrue(len(ids) > 0)

    def test_all_entity_ids_have_dot(self):
        """Every entity_id should be in domain.object_id format."""
        for eid in get_all_entity_ids():
            self.assertIn(".", eid, f"Entity ID missing dot: {eid}")

    def test_no_duplicate_entity_ids_within_tab(self):
        """No tab should list the same entity_id twice."""
        for tab in TABS:
            seen = set()
            for _group, devices in tab["devices"].items():
                for dev in devices:
                    eid = dev["entity_id"]
                    self.assertNotIn(eid, seen, f"Duplicate {eid} in tab {tab['key']}")
                    seen.add(eid)


class HaClientTests(TestCase):
    """Tests for ha_client.py (mocked HTTP)."""

    def setUp(self):
        # The hub's provider reads HA from Settings (none in the test DB);
        # point bdh_sdk.ha at a fixed instance so the mocked HTTP path runs.
        from bdh_sdk import ha as sdk_ha

        class _Provider:
            def connection(self, instance=None):
                return ("http://ha.test:8123", "token")

            def instances(self):
                return [{"id": "ha", "name": "HA", "site": "", "default": True}]

        previous = sdk_ha._provider
        sdk_ha.set_provider(_Provider())
        self.addCleanup(sdk_ha.set_provider, previous)

    @patch("device_control.ha_client.requests.get")
    def test_get_entity_state_success(self, mock_get):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "entity_id": "switch.test",
            "state": "on",
            "attributes": {"friendly_name": "Test"},
        }
        mock_get.return_value = mock_resp

        result = get_entity_state("switch.test")
        self.assertIsNotNone(result)
        self.assertEqual(result["state"], "on")

    @patch("device_control.ha_client.requests.get")
    def test_get_entity_state_failure(self, mock_get):
        mock_resp = MagicMock()
        mock_resp.status_code = 404
        mock_get.return_value = mock_resp

        result = get_entity_state("switch.nonexistent")
        self.assertIsNone(result)

    @patch("device_control.ha_client.requests.get")
    def test_get_entity_states_filters(self, mock_get):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = [
            {"entity_id": "switch.a", "state": "on", "attributes": {}},
            {"entity_id": "switch.b", "state": "off", "attributes": {}},
            {"entity_id": "switch.c", "state": "on", "attributes": {}},
        ]
        mock_get.return_value = mock_resp

        result = get_entity_states(["switch.a", "switch.c"])
        self.assertEqual(len(result), 2)
        self.assertIn("switch.a", result)
        self.assertIn("switch.c", result)
        self.assertNotIn("switch.b", result)

    @patch("device_control.ha_client.requests.post")
    def test_call_service_success(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_post.return_value = mock_resp

        success, error = call_service("switch", "turn_on", "switch.test")
        self.assertTrue(success)
        self.assertIsNone(error)

    @patch("device_control.ha_client.requests.post")
    def test_call_service_failure(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.status_code = 500
        mock_resp.text = "Internal Server Error"
        mock_post.return_value = mock_resp

        success, error = call_service("switch", "turn_on", "switch.test")
        self.assertFalse(success)
        self.assertIn("500", error)


class ViewTests(TestCase):
    """Tests for device_control views."""

    def test_main_page_renders(self):
        resp = self.client.get(reverse("device_control"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Controls")
        self.assertContains(resp, "dc-tab")

    def test_filter_bar_visible_on_initial_load(self):
        """The filter bar must not be hidden when the first tab is filterable."""
        first_tab_key = TABS[0]["key"]
        resp = self.client.get(reverse("device_control"))
        content = resp.content.decode()

        if first_tab_key in FILTERABLE_TABS:
            # Filter bar should NOT have the 'hidden' class
            self.assertNotIn(
                'dc-filter-bar hidden',
                content,
                "Filter bar is hidden on initial load but the first tab "
                f"('{first_tab_key}') is filterable — it should be visible.",
            )
        else:
            # Filter bar SHOULD have the 'hidden' class
            self.assertIn('dc-filter-bar hidden', content)

    def test_main_page_has_all_tabs(self):
        resp = self.client.get(reverse("device_control"))
        for tab in TABS:
            self.assertContains(resp, tab["label"])

    @patch("device_control.views.get_entity_states")
    def test_states_endpoint(self, mock_states):
        mock_states.return_value = {
            "switch.living_room_tv_socket_1": {
                "state": "on",
                "attributes": {"friendly_name": "Living Room TV Socket 1"},
            }
        }
        resp = self.client.get(reverse("device_control_states"))
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("switch.living_room_tv_socket_1", data)
        self.assertEqual(data["switch.living_room_tv_socket_1"]["state"], "on")

    def test_action_requires_post(self):
        resp = self.client.get(reverse("device_control_action"))
        self.assertEqual(resp.status_code, 405)

    @patch("device_control.views.call_service")
    def test_action_toggle_switch(self, mock_call):
        mock_call.return_value = (True, None)
        resp = self.client.post(
            reverse("device_control_action"),
            data='{"entity_id": "switch.living_room_tv_socket_1", "action": "on", "type": "switch"}',
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["ok"])
        mock_call.assert_called_once_with("switch", "turn_on", "switch.living_room_tv_socket_1", extra_data=None)

    def test_action_rejects_unknown_entity(self):
        resp = self.client.post(
            reverse("device_control_action"),
            data='{"entity_id": "switch.evil_entity", "action": "on", "type": "switch"}',
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 403)

    def test_action_rejects_bad_json(self):
        resp = self.client.post(
            reverse("device_control_action"),
            data="not json",
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400)

    def test_action_rejects_unknown_action(self):
        # The request's "type" is ignored (the domain comes from the entity,
        # see test_plan's test_service_domain_comes_from_the_entity_not_the_request);
        # an action the entity's domain doesn't have is a clean 400.
        resp = self.client.post(
            reverse("device_control_action"),
            data='{"entity_id": "switch.living_room_tv_socket_1", "action": "set_temperature", "type": "thermostat"}',
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400)

    @patch("device_control.views.call_service")
    def test_action_cover_open(self, mock_call):
        mock_call.return_value = (True, None)
        resp = self.client.post(
            reverse("device_control_action"),
            data='{"entity_id": "cover.kitchen_left_window", "action": "open", "type": "cover"}',
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        mock_call.assert_called_once_with("cover", "open_cover", "cover.kitchen_left_window", extra_data=None)

    @patch("device_control.views.call_service")
    def test_action_ha_error_returns_502(self, mock_call):
        mock_call.return_value = (False, "HA timeout")
        resp = self.client.post(
            reverse("device_control_action"),
            data='{"entity_id": "switch.living_room_tv_socket_1", "action": "off", "type": "switch"}',
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 502)
        data = resp.json()
        self.assertFalse(data["ok"])


class FireplaceRemovedTests(TestCase):
    """The fireplace moved to its own app (bdh-app-fireplace); Controls must
    not show, route or serve it."""

    def test_no_fireplace_tab_panel_assets_or_routes(self):
        self.assertNotIn("fireplace", [t["key"] for t in TABS])
        content = self.client.get(reverse("device_control")).content.decode()
        for needle in ('id="panel-fireplace"', "switchTab('fireplace'", "fireplace.js",
                       "fireplace.css", "fpCard", "fitFireplace", "data-card-url"):
            with self.subTest(needle=needle):
                self.assertNotIn(needle, content)
        for name in ("device_control_fireplace_states", "device_control_fireplace_action",
                     "device_control_fireplace_card"):
            with self.subTest(name=name), self.assertRaises(NoReverseMatch):
                reverse(name)
        for path in ("api/fireplace/states/", "api/fireplace/action/", "api/fireplace/card.js"):
            with self.subTest(path=path):
                url = reverse("device_control") + path
                self.assertEqual(self.client.get(url).status_code, 404)


class GemstoneRemovedTests(TestCase):
    """Gemstone Lights moved to its own app; Controls must not show or route it."""

    def test_no_gemstone_tab_panel_assets_or_routes(self):
        self.assertNotIn("gemstone", [t["key"] for t in TABS])
        content = self.client.get(reverse("device_control")).content.decode().lower()
        self.assertNotIn("gemstone", content)
        for name in ("device_control_gemstone_states", "device_control_gemstone_action"):
            with self.subTest(name=name), self.assertRaises(NoReverseMatch):
                reverse(name)


@tag('selenium')
class DeviceControlShadesSliderTest(StaticLiveServerTestCase):
    """Ensure shade cards render a position slider that fits within the card."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from selenium import webdriver
        from tests.selenium_helpers import get_chrome_options
        cls.browser = webdriver.Chrome(options=get_chrome_options())
        cls.browser.execute_cdp_cmd('Emulation.setDeviceMetricsOverride', {
            'width': 1920,
            'height': 1080,
            'deviceScaleFactor': 1,
            'mobile': False,
        })

    @classmethod
    def tearDownClass(cls):
        cls.browser.quit()
        super().tearDownClass()

    def test_shade_slider_visible(self):
        """Each shade card must contain a visible position slider."""
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        from selenium.webdriver.support import expected_conditions as EC

        self.browser.get(self.live_server_url + reverse("device_control"))

        # Click the Shades tab
        WebDriverWait(self.browser, 10).until(
            EC.presence_of_element_located((By.CLASS_NAME, "dc-tab"))
        )
        for tab_btn in self.browser.find_elements(By.CLASS_NAME, "dc-tab"):
            if "Shades" in tab_btn.text:
                tab_btn.click()
                break

        # Wait for shade cards to appear
        WebDriverWait(self.browser, 10).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, ".dc-cover-slider"))
        )

        # Check every shade card's slider
        cards = self.browser.find_elements(By.CSS_SELECTOR, "[data-type='cover']")
        self.assertTrue(len(cards) > 0, "No shade cards found")

        for card in cards:
            card_rect = card.rect
            card_right = card_rect['x'] + card_rect['width']

            sliders = card.find_elements(By.CSS_SELECTOR, ".dc-cover-slider")
            self.assertEqual(len(sliders), 1,
                             f"Expected 1 slider in card, found {len(sliders)}")

            slider = sliders[0]
            slider_rect = slider.rect
            slider_right = slider_rect['x'] + slider_rect['width']

            # Slider must not extend beyond the card
            self.assertLessEqual(
                slider_right, card_right + 1,
                f"Slider right edge ({slider_right}px) extends "
                f"beyond card right edge ({card_right}px)"
            )

            # Slider must have positive visible dimensions
            self.assertGreater(
                slider_rect['width'], 0,
                "Slider has zero width — not visible"
            )
            self.assertGreater(
                slider_rect['height'], 0,
                "Slider has zero height — not visible"
            )


@tag('selenium')
class DeckHeaterOffTimeBrowserTest(StaticLiveServerTestCase):
    """#76: the Deck Heaters tile shows "On until 8:25 PM" while a guest's
    auto-off is pending, inside its card, at the wall screen's and a phone's
    width; the time goes away when the heaters are off, and the wall tile
    keeps its size either way."""

    HEATERS = "switch.patio_deck_heaters"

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
        import datetime as dt
        from zoneinfo import ZoneInfo
        self.ha = {self.HEATERS: {"state": "on", "attributes": {"friendly_name": "Deck Heaters"}}}
        at = dt.datetime(2026, 11, 27, 20, 25, tzinfo=ZoneInfo("America/Vancouver"))
        for p in (patch("device_control.views.get_entity_states", side_effect=lambda ids: {
                      e: s for e, s in self.ha.items() if e in ids}),
                  patch("device_control.views.appliances.pending", return_value={self.HEATERS: at})):
            p.start()
            self.addCleanup(p.stop)
        tz = override_settings(TIME_ZONE="America/Vancouver")
        tz.enable()
        self.addCleanup(tz.disable)

    def open_deck(self, width, height):
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        self.browser.execute_cdp_cmd('Emulation.setDeviceMetricsOverride', {
            'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': width <= 600})
        self.browser.get(self.live_server_url + reverse("device_control"))
        tab = WebDriverWait(self.browser, 10).until(
            lambda b: b.find_element(By.CSS_SELECTOR, '.dc-tab[data-tab="deck"]'))
        tab.click()
        return WebDriverWait(self.browser, 10).until(
            lambda b: b.find_element(By.ID, "offat-switchpatio_deck_heaters"))

    def shot(self, name, width, height):
        shots = os.environ.get("DC_SHOTS")
        if shots:
            self.browser.save_screenshot(os.path.join(shots, "%s_%dx%d.png" % (name, width, height)))

    def settled(self):
        """No transition or finite animation still running (layout is final)."""
        from selenium.webdriver.support.ui import WebDriverWait
        WebDriverWait(self.browser, 5).until(lambda x: not x.execute_script(
            "return document.getAnimations().filter(a => a.playState === 'running'"
            " && a.effect && a.effect.getComputedTiming().iterations !== Infinity).length"))

    def open_deck_ready(self, width, height):
        """open_deck, the heaters shown off, and a page that can post. In a
        fresh test browser (and now and then later) the live test server's
        page can come up without its session cookie, so every post gets the
        hub's 403 "csrf": load it again until a harmless post doesn't."""
        probe = """const done = arguments[0];
            fetch(ACTION_URL, {method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRFToken': CSRF},
                               body: JSON.stringify({entity_id: 'switch.not_a_device', action: 'on', type: 'switch'})})
              .then(r => r.text()).then(t => done(t.indexOf('"csrf"') < 0)).catch(() => done(false));"""
        for _ in range(5):
            line = self.open_deck(width, height)
            self.wait_off()
            if self.browser.execute_async_script(probe):
                return line
        self.fail("every post got the hub's csrf 403")

    def wait_off(self):
        from selenium.webdriver.support.ui import WebDriverWait
        WebDriverWait(self.browser, 10).until(lambda x: x.execute_script(
            "return entityStates['%s'] && entityStates['%s'].state === 'off'" % (self.HEATERS, self.HEATERS)))

    def test_off_time_on_the_tile(self):
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        b = self.browser
        for width, height in ((1920, 1080), (1280, 800), (390, 844)):
            with self.subTest(width=width):
                self.ha[self.HEATERS]["state"] = "off"
                line = self.open_deck(width, height)
                self.wait_off()
                card = b.find_element(By.ID, "card-switchpatio_deck_heaters")
                toggle = card.find_element(By.CSS_SELECTOR, ".dc-toggle")
                self.settled()
                off_card, off_toggle = card.rect, toggle.rect
                self.assertFalse(line.is_displayed())
                self.shot("5_tile_off", width, height)
                self.ha[self.HEATERS]["state"] = "on"
                b.execute_script("fetchStates()")
                WebDriverWait(b, 10).until(lambda x: line.is_displayed())
                self.assertEqual(line.text, "On until 8:25 PM")
                # All of it: not cut off with an ellipsis (the phone row).
                self.assertLessEqual(b.execute_script("return arguments[0].scrollWidth - arguments[0].clientWidth", line), 0)
                # At least the name's size.
                size = "return parseFloat(getComputedStyle(arguments[0]).fontSize)"
                name = card.find_element(By.CSS_SELECTOR, ".dc-card-name")
                self.assertGreaterEqual(b.execute_script(size, line), b.execute_script(size, name))
                c, r = card.rect, line.rect
                self.assertGreaterEqual(r["x"], c["x"])
                self.assertLessEqual(r["x"] + r["width"], c["x"] + c["width"] + 1)
                self.assertLessEqual(r["y"] + r["height"], c["y"] + c["height"] + 1)
                t = toggle.rect
                self.assertLessEqual(t["x"] + t["width"], c["x"] + c["width"] + 1)
                if width > 600:
                    # The wall tile doesn't move under the finger: the same
                    # size, the toggle in the same place, off and on (once
                    # the on state's transitions have finished).
                    self.settled()
                    c, t = card.rect, toggle.rect
                    self.assertEqual(c["height"], off_card["height"])
                    self.assertEqual(t["y"], off_toggle["y"])
                self.shot("5_tile_guest_on", width, height)
                # Off: the time goes (and the tile keeps its size).
                self.ha[self.HEATERS]["state"] = "off"
                b.execute_script("fetchStates()")
                WebDriverWait(b, 10).until(lambda x: not line.is_displayed())
                if width > 600:
                    self.assertEqual(card.rect["height"], off_card["height"])

    def test_a_timer_error_shows_the_plans_message_on_the_tile(self):
        """#76 review: a guest's on whose deadline couldn't be saved. The tile
        shows the plan's message with the name in front, plus the badge, and
        the state it's in now: off again, or (when that failed too) on, still
        showing the off time its deadline in memory keeps (#76 UX copy)."""
        import datetime as dt
        import time

        from django.utils import timezone
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait

        from device_control import appliances
        undo_ok = {"v": True}
        self.addCleanup(appliances._reset)  # the deadline this leaves in memory
        at = appliances.pending()[self.HEATERS]  # setUp's 8:25 PM
        start = at - dt.timedelta(minutes=120)  # a guest's on now is due at 8:25 PM
        due = {}

        def call(domain, service, eid, extra_data=None):
            if service == "turn_on":
                self.ha[self.HEATERS]["state"] = "on"
                return True, None
            if undo_ok["v"]:
                self.ha[self.HEATERS]["state"] = "off"
                return True, None
            return False, "boom"
        for p in (patch("device_control.views.call_service", side_effect=call),
                  patch("device_control.appliances._save", side_effect=RuntimeError("state store down")),
                  patch("device_control.appliances.auto_off_minutes", return_value=120),
                  patch("device_control.appliances._now",
                        side_effect=lambda now=None: timezone.localtime(now) if now else start),
                  patch("device_control.views.appliances.pending", side_effect=lambda: dict(due))):
            p.start()
            self.addCleanup(p.stop)
        b = self.browser
        still_on = ("Deck Heaters: they're on and should still turn off at 8:25 PM, but the auto-off timer "
                    "couldn't be saved. To be sure, please turn them off when you're done.")
        off_again = "Deck Heaters: couldn't start the auto-off timer, so they're off again. Try again in a minute."
        for undone, error in ((True, off_again), (False, still_on)):
            for width, height in ((1920, 1015), (390, 844)):
                with self.subTest(undone=undone, width=width):
                    appliances._reset()
                    undo_ok["v"] = undone
                    due.clear()
                    if not undone:
                        due[self.HEATERS] = at  # what memory keeps, as the poll shows it
                    self.ha[self.HEATERS]["state"] = "off"
                    line = self.open_deck_ready(width, height)
                    b.execute_script("document.getElementById('btn-switchpatio_deck_heaters').click()")
                    # The hub's toast (bdh.toast; opened on its own, the page's).
                    toast = WebDriverWait(b, 10).until(lambda x: next(
                        (e for e in x.find_elements(By.CSS_SELECTOR, ".bdh-toast, #dc-toast.show")
                         if e.is_displayed() and "auto-off" in e.text), None))
                    self.assertEqual(toast.text, error)
                    card = b.find_element(By.ID, "card-switchpatio_deck_heaters")
                    self.assertTrue(card.find_elements(By.CSS_SELECTOR, ".dc-fail-badge"))
                    self.assertEqual(b.find_element(By.ID, "btn-switchpatio_deck_heaters").is_selected(),
                                     not undone)
                    if undone:
                        self.assertFalse(line.is_displayed())   # off: no time
                    else:
                        # On, its deadline kept in memory: the time stays, from
                        # the reply and from the polls after it.
                        self.assertTrue(line.is_displayed())
                        self.assertEqual(line.text, "On until 8:25 PM")
                    t = toast.rect
                    self.assertGreaterEqual(t["x"], 0)
                    self.assertLessEqual(t["x"] + t["width"], width)
                    if not undone:
                        self.shot("6_tile_still_on_error", width, height)
                    WebDriverWait(b, 15).until(lambda x: not x.execute_script("return toggleCooldowns.size"))
                    if not undone:
                        b.execute_script("fetchStates()")
                        time.sleep(0.5)
                        self.assertEqual(line.text, "On until 8:25 PM")


class ScenesTests(TestCase):
    STATES = [
        {"entity_id": "scene.movie", "state": "x",
         "attributes": {"friendly_name": "Movie", "icon": "mdi:movie"}},
        {"entity_id": "scene.party", "state": "x",
         "attributes": {"friendly_name": "Party", "icon": "mdi:nope"}},
        {"entity_id": "light.a", "state": "on", "attributes": {"friendly_name": "A"}},
    ]

    def test_get_scenes_maps_icons_and_skips_other_entities(self):
        from device_control.scenes import DEFAULT_ICON, get_scenes
        self.assertEqual(get_scenes(self.STATES), [
            {"id": "scene.movie", "name": "Movie", "icon": "fa-solid fa-film"},
            {"id": "scene.party", "name": "Party", "icon": DEFAULT_ICON},
        ])

    def test_filter_reads_new_and_legacy_names(self):
        from device_control.scenes import get_scenes
        for var in ("BDH_DEVICE_CONTROL_SCENES_FILTER", "BDH_SCENES_FILTER", "SCENE_FILTER"):
            with self.subTest(var=var), patch.dict(os.environ, {var: " party ,other"}):
                self.assertEqual([s["id"] for s in get_scenes(self.STATES)], ["scene.party"])

    @patch("device_control.scenes.get_all_states")
    def test_scenes_api_lists_scenes(self, mock_states):
        mock_states.return_value = self.STATES
        resp = self.client.get(reverse("device_control_scenes"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual([s["name"] for s in resp.json()["scenes"]], ["Movie", "Party"])

    @patch("device_control.scenes.get_all_states", side_effect=views.HAError("down"))
    def test_scenes_api_reports_ha_errors(self, _):
        resp = self.client.get(reverse("device_control_scenes"))
        self.assertEqual(resp.status_code, 502)

    @patch("device_control.scenes.call_service", return_value=(True, None))
    @patch("device_control.scenes.get_all_states")
    def test_activate_only_known_scenes(self, mock_states, mock_call):
        mock_states.return_value = self.STATES
        url = reverse("device_control_scene_action")
        for scene_id in ("scene.unknown", "light.a"):
            resp = self.client.post(url, json.dumps({"scene_id": scene_id}),
                                    content_type="application/json")
            self.assertEqual(resp.status_code, 400)
        mock_call.assert_not_called()
        resp = self.client.post(url, json.dumps({"scene_id": "scene.movie"}),
                                content_type="application/json")
        self.assertEqual(resp.json(), {"ok": True})
        mock_call.assert_called_once_with("scene", "turn_on", "scene.movie")

    def test_scenes_is_the_first_tab(self):
        self.assertEqual(TABS[0]["key"], "scenes")


class HomepageHookTests(TestCase):
    STATES = [
        {"entity_id": "climate.living", "state": "heat"},
        {"entity_id": "climate.bedroom", "state": "off"},
        {"entity_id": "climate.nest", "state": "heat"},
        {"entity_id": "light.a", "state": "on", "attributes": {}},
        {"entity_id": "light.b", "state": "on", "attributes": {}},
        {"entity_id": "light.c", "state": "off", "attributes": {}},
        {"entity_id": "light.group", "state": "on", "attributes": {"entity_id": ["light.a"]}},
        {"entity_id": "light.office_ap_led", "state": "on", "attributes": {}},
        {"entity_id": "switch.d", "state": "on", "attributes": {}},
    ]
    TABS = [{"devices": {"Room": [
        {"entity_id": "light.a", "type": "light"},
        {"entity_id": "light.b", "type": "light"},
        {"entity_id": "light.c", "type": "light"},
        {"entity_id": "switch.d", "type": "switch"},
    ]}}]

    def setUp(self):
        patcher = patch("device_control.homepage.get_all_states", return_value=self.STATES)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch("device_control.homepage.TABS", self.TABS)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_status_counts_configured_lights_only(self):
        from device_control.homepage import status
        result = status()
        self.assertEqual(result.text, "2 lights on")
        self.assertEqual(result.level, "on")

    def test_status_when_all_lights_are_off(self):
        # A lit (Napoleon) fireplace climate entity no longer counts as "on".
        from device_control.homepage import status
        states = [{"entity_id": "climate.living", "state": "heat"},
                  {"entity_id": "light.a", "state": "off", "attributes": {}}]
        with patch("device_control.homepage.get_all_states", return_value=states):
            result = status()
        self.assertEqual(result.text, "All lights off")
        self.assertEqual(result.level, "info")

    def test_one_light_is_singular(self):
        from device_control.homepage import status
        states = [{"entity_id": "light.a", "state": "on", "attributes": {}}]
        with patch("device_control.homepage.get_all_states", return_value=states):
            self.assertEqual(status().text, "1 light on")

    def test_shortcuts_are_scenes_only(self):
        from device_control.homepage import shortcuts
        self.assertEqual(shortcuts(), [])
        states = ScenesTests.STATES + self.STATES
        with patch("device_control.homepage.get_all_states", return_value=states):
            items = shortcuts()
        self.assertEqual([(s.id, s.title) for s in items], [
            ("scene-movie", "Movie"), ("scene-party", "Party")])

    def test_fireplaces_off_shortcut_is_gone(self):
        from device_control.homepage import run_shortcut
        with self.assertRaises(ValueError):
            run_shortcut("fireplaces_off")

    @patch("device_control.scenes.call_service", return_value=(True, None))
    @patch("device_control.scenes.get_all_states", return_value=ScenesTests.STATES)
    def test_scene_shortcut_activates_only_known_scenes(self, _, mock_call):
        from device_control.homepage import run_shortcut
        self.assertIsNone(run_shortcut("scene-movie"))
        mock_call.assert_called_once_with("scene", "turn_on", "scene.movie")
        with self.assertRaises(ValueError):
            run_shortcut("scene-unknown")


class ManifestTests(TestCase):
    def test_hub_api_2_manifest(self):
        from device_control.plugin import spec
        m = spec.manifest()
        self.assertEqual(m["api_version"], 2)
        self.assertEqual((m["network"], m["lifecycle"], m["memory_mb"]), ("none", "always", 96))
        perms = m["permissions"]
        self.assertIn("ha.call:cover.set_cover_position", perms)
        self.assertIn("ha.call:scene.turn_on", perms)
        # The fireplace's grants went with it to bdh-app-fireplace.
        self.assertNotIn("media", perms)
        self.assertFalse([p for p in perms if p.split(":", 1)[-1].split(".", 1)[0]
                          in ("climate", "number", "select")])
        self.assertFalse([p for p in perms if p.endswith(":*") or p == "ha.read:*"])

    def test_settings(self):
        from bdh_sdk.plugins import INT
        from device_control.plugin import spec
        self.assertEqual([s.key for s in spec.settings], ["scenes_filter", "heater_auto_off_minutes"])
        auto_off = spec.settings[1]
        self.assertEqual((auto_off.type, auto_off.default, auto_off.minimum), (INT, 120, 0))


class HubFrameLayoutTests(TestCase):
    """The app renders inside the hub's iframe, below the hub navbar, so its
    CSS must not reserve space for that navbar (e.g. sticky ``top: 62px``,
    which left the tab bar floating over the scrolled controls)."""

    def test_no_hub_navbar_offsets(self):
        import pathlib
        import re
        root = pathlib.Path(__file__).resolve().parent
        pattern = re.compile(r"top\s*:\s*6[0-9]px|100vh\s*-\s*6[0-9]px")
        hits = []
        for path in list(root.glob("templates/**/*.html")) + list(root.glob("static/**/*.css")):
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if pattern.search(line):
                    hits.append(f"{path.relative_to(root)}:{n}: {line.strip()}")
        self.assertEqual(hits, [])


class BrokerTests(TestCase):
    """In its container the app reaches HA and its secrets through the hub broker."""

    STATES = [
        {"entity_id": "light.a", "state": "on", "attributes": {}},
        {"entity_id": "climate.living", "state": "heat", "attributes": {}},
        {"entity_id": "scene.movie", "state": "x", "attributes": {"friendly_name": "Movie"}},
    ]

    def setUp(self):
        from bdh_sdk.testing import FakeBroker

        self.broker = FakeBroker(
            grants=("settings.get", "secrets.get", "ha.get_all_states", "ha.get_entity_states",
                    "ha.call_service"),
            install=True, app_id="device_control")
        self.broker.start()
        self.addCleanup(self.broker.stop)
        self.broker.on("ha.get_all_states", lambda p: self.STATES)
        self.broker.on("ha.call_service", lambda p: [True, None])
        patcher = patch("device_control.homepage.TABS",
                        [{"devices": {"Room": [{"entity_id": "light.a", "type": "light"}]}}])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_action_calls_service_through_broker(self):
        eid = "switch.living_room_tv_socket_1"
        resp = self.client.post(reverse("device_control_action"),
                                data=json.dumps({"entity_id": eid, "action": "on", "type": "switch"}),
                                content_type="application/json")
        self.assertEqual(resp.status_code, 200)
        (call,) = self.broker.ops("ha.call_service")
        self.assertEqual(call["entity_id"], eid)

    def test_refused_call_is_a_502_not_a_crash(self):
        self.broker.grants = ["settings.get", "secrets.get", "ha.get_all_states"]
        eid = "switch.living_room_tv_socket_1"
        resp = self.client.post(reverse("device_control_action"),
                                data=json.dumps({"entity_id": eid, "action": "on", "type": "switch"}),
                                content_type="application/json")
        self.assertEqual(resp.status_code, 502)

    def test_status_never_mentions_fireplaces(self):
        # Even with Napoleon climate entities in HA (and ha.registry granted),
        # the homepage status is lights-only and the registry is never read.
        self.broker.grants.append("ha.registry")
        self.broker.registry = {
            "entities": [{"entity_id": "climate.living", "device_id": "d1", "platform": "napoleon",
                          "translation_key": None, "disabled_by": None}],
            "devices": [{"id": "d1", "name": "Living", "name_by_user": None}],
            "unit_system": {"temperature": "°C"},
        }
        from device_control.homepage import shortcuts, status
        result = status()
        self.assertEqual(result.text, "1 light on")
        self.assertNotIn("fireplace", result.text.lower())
        self.assertEqual([s.id for s in shortcuts()], ["scene-movie"])
        self.assertFalse(self.broker.ops("ha.registry"))


class AssistantToolTests(TestCase):
    """The assistant's scene tools, run the way the hub runs them (FakeBroker sessions)."""

    STATES = ScenesTests.STATES

    def setUp(self):
        from bdh_sdk import Stay
        from bdh_sdk.testing import FakeBroker

        self.broker = FakeBroker(grants=("settings.get", "ha.get_all_states", "ha.call_service", "tools.*"),
                                 install=True, app_id="device_control")
        self.broker.start()
        self.addCleanup(self.broker.stop)
        self.states = list(self.STATES)
        self.broker.on("ha.get_all_states", lambda p: self.states)
        self.service_result = [True, None]
        self.broker.on("ha.call_service", lambda p: self.service_result)
        self.broker.stay = Stay(guest="Smith")  # a voice session during a stay is in guest mode

    def session(self, mode="guest"):
        """Offer the app's tools for ``mode`` the way the hub does and open a session."""
        from bdh_sdk import tools as sdk_tools
        from device_control import assistant

        self.broker.assistant_tools.clear()
        for tool in assistant.tools(mode=mode):
            self.broker.add_tool(tool, lambda args, t=tool.id: assistant.run_tool(t, args, mode=mode))
        return sdk_tools.open_session()

    def call(self, name, args=None):
        from bdh_sdk import tools as sdk_tools
        return sdk_tools.call_tool(self.session(), name, args)

    def test_every_mode_gets_the_tools_with_the_scene_names(self):
        from bdh_sdk import ALL_MODES
        from device_control import assistant
        for mode in sorted(ALL_MODES):
            with self.subTest(mode=mode):
                tools = {t.id: t for t in assistant.tools(mode=mode)}
                self.assertEqual(list(tools), ["list_scenes", "activate_scene", "list_blinds", "set_blinds", "list_lights", "set_lights",
                                       "list_heaters_fans", "set_heaters_fans"])
                self.assertEqual(tools["list_scenes"].modes, ALL_MODES)
                self.assertTrue(tools["list_scenes"].readonly)
                self.assertEqual(tools["activate_scene"].modes, ALL_MODES)
                self.assertFalse(tools["activate_scene"].readonly)
                self.assertEqual(tools["activate_scene"].params["properties"]["scene"]["enum"],
                                 ["Movie", "Party"])

    def test_guest_session_lists_the_tools(self):
        from bdh_sdk import tools as sdk_tools
        listed = sdk_tools.list_tools(self.session())
        self.assertEqual([t["name"] for t in listed], ["activate_scene", "list_blinds", "list_heaters_fans", "list_lights", "list_scenes",
                                                       "set_blinds", "set_heaters_fans", "set_lights"])

    def test_list_scenes(self):
        self.assertEqual(self.call("list_scenes"), {"ok": True, "result": "Scenes: Movie, Party."})

    def test_list_scenes_honours_the_filter(self):
        with patch("device_control.scenes.scene_filter", return_value=["party"]):
            self.assertEqual(self.call("list_scenes")["result"], "Scenes: Party.")
            from device_control import assistant
            activate = assistant.tools()[1]
            self.assertEqual(activate.params["properties"]["scene"]["enum"], ["Party"])

    def test_activate_scene(self):
        self.assertEqual(self.call("activate_scene", {"scene": "Movie"}),
                         {"ok": True, "result": "The Movie scene is on."})
        (call,) = self.broker.ops("ha.call_service")
        self.assertEqual((call["domain"], call["service"], call["entity_id"]), ("scene", "turn_on", "scene.movie"))

    def test_bad_arguments_never_reach_home_assistant(self):
        for args in ({}, {"scene": "Disco"}, {"scene": 3}, {"scene": "Movie", "room": "den"}):
            with self.subTest(args=args):
                answer = self.call("activate_scene", args)
                self.assertFalse(answer["ok"])
                self.assertIn("invalid arguments", answer["error"])
        self.assertEqual(self.broker.ops("ha.call_service"), [])

    def test_names_match_loosely_and_unknown_ones_list_the_scenes(self):
        from bdh_sdk.tools import ToolError
        from device_control.assistant import run_tool
        self.assertEqual(run_tool("activate_scene", {"scene": "  movie  scene"}), "The Movie scene is on.")
        self.assertEqual(run_tool("activate_scene", {"scene": "scene.party"}), "The Party scene is on.")
        with self.assertRaisesRegex(ToolError, "no scene called 'Disco'.*Movie, Party"):
            run_tool("activate_scene", {"scene": "Disco"})
        with self.assertRaises(ToolError):
            run_tool("nope", {})

    def test_failed_scene_is_reported(self):
        self.service_result = [False, "boom"]
        answer = self.call("activate_scene", {"scene": "Party"})
        self.assertEqual(answer, {"ok": False, "error": "The Party scene didn't start: Home Assistant reported a problem."})

    def test_no_scenes(self):
        self.states = [s for s in self.states if not s["entity_id"].startswith("scene.")]
        from device_control import assistant
        activate = assistant.tools()[1]
        self.assertNotIn("enum", activate.params["properties"]["scene"])
        self.assertEqual(self.call("list_scenes")["result"], assistant.NO_SCENES)
        self.assertEqual(self.call("activate_scene", {"scene": "Movie"})["error"], assistant.NO_SCENES)

    def test_home_assistant_down(self):
        from device_control import assistant
        patcher = patch("device_control.scenes.get_all_states", side_effect=views.HAError("down"))
        patcher.start()
        self.addCleanup(patcher.stop)
        tools = assistant.tools()
        self.assertEqual([t.id for t in tools], ["list_scenes", "activate_scene", "list_blinds", "set_blinds", "list_lights", "set_lights",
                                       "list_heaters_fans", "set_heaters_fans"])
        self.assertNotIn("enum", tools[1].params["properties"]["scene"])
        self.assertEqual(self.call("list_scenes"), {"ok": False, "error": assistant.HA_DOWN})
        self.assertEqual(self.call("activate_scene", {"scene": "Movie"}), {"ok": False, "error": assistant.HA_DOWN})

    def test_hooks_serialise(self):
        from bdh_sdk import hooks
        from device_control.plugin import spec
        listed = hooks.run(spec, "tools", mode="guest")
        self.assertEqual([t["id"] for t in listed], ["list_scenes", "activate_scene", "list_blinds", "set_blinds", "list_lights", "set_lights",
                                       "list_heaters_fans", "set_heaters_fans"])
        for i in (1, 3):
            self.assertEqual(listed[i]["modes"], ["admin", "guest"])
        self.assertEqual(hooks.run(spec, "run_tool", tool_id="list_scenes", args={}, mode="guest"),
                         "Scenes: Movie, Party.")


class AssistantBlindToolTests(TestCase):
    """The assistant's blind tools: loose names, rooms, floors, positions, HA down."""

    def setUp(self):
        from bdh_sdk import Stay
        from bdh_sdk.testing import FakeBroker

        self.broker = FakeBroker(grants=("settings.get", "ha.get_all_states", "ha.get_entity_states",
                                         "ha.call_service", "tools.*"),
                                 install=True, app_id="device_control")
        self.broker.start()
        self.addCleanup(self.broker.stop)
        self.broker.stay = Stay(guest="Smith")
        self.broker.on("ha.get_all_states", lambda p: [])
        self.states = {
            "cover.kitchen_left_window": {"state": "open", "attributes": {"current_position": 100}},
            "cover.kitchen_right_window": {"state": "open", "attributes": {"current_position": 40}},
            "cover.living_room_large_window_shade": {"state": "closing", "attributes": {"current_position": 70}},
            "cover.living_room_small_window": {"state": "closed", "attributes": {"current_position": 0}},
            "cover.office_large_window_shades": {"state": "closed", "attributes": {}},
        }
        self.broker.on("ha.get_entity_states",
                       lambda p: {eid: dict(self.states[eid], entity_id=eid)
                                  for eid in p["entity_ids"] if eid in self.states})
        self.failing = set()
        self.broker.on("ha.call_service",
                       lambda p: [False, "boom"] if p["entity_id"] in self.failing else [True, None])

    def call(self, name, args=None, mode="guest"):
        from bdh_sdk import tools as sdk_tools
        from device_control import assistant

        self.broker.assistant_tools.clear()
        for tool in assistant.tools(mode=mode):
            self.broker.add_tool(tool, lambda a, t=tool.id: assistant.run_tool(t, a, mode=mode))
        return sdk_tools.call_tool(sdk_tools.open_session(), name, args)

    def moved(self):
        return [(c["service"], c["entity_id"], c.get("extra_data"))
                for c in self.broker.ops("ha.call_service")]

    def test_every_mode_gets_the_blind_tools(self):
        from bdh_sdk import ALL_MODES
        from device_control import assistant
        for mode in sorted(ALL_MODES):
            with self.subTest(mode=mode):
                tools = {t.id: t for t in assistant.tools(mode=mode)}
                self.assertEqual(tools["list_blinds"].modes, ALL_MODES)
                self.assertTrue(tools["list_blinds"].readonly)
                self.assertEqual(tools["set_blinds"].modes, ALL_MODES)
                self.assertFalse(tools["set_blinds"].readonly)
                self.assertEqual(tools["set_blinds"].params["required"], ["action", "blinds"])

    def test_every_blind_matches_its_own_name_with_or_without_device_words(self):
        # Regression (fireplace bug class): normalise both sides, so a suffix like
        # "Window"/"Shade" on the request or on the name never stops a match.
        from device_control import blinds
        for b in blinds.blinds():
            base = b["label"]
            for word in (" Window", " Shades", " Shade", " Roller Shade"):
                base = base.removesuffix(word)
            for text in (b["label"], f"the {b['label']} blinds", b["label"].lower(), base,
                         f"{base} shade", f"{base} window blinds", f"  the  {base.upper()}  "):
                with self.subTest(text=text):
                    self.assertEqual([x["entity_id"] for x in blinds.resolve(text)], [b["entity_id"]])

    def test_suffix_on_either_side(self):
        self.assertEqual(self.call("set_blinds", {"action": "close", "blinds": "living room large window shade"}),
                         {"ok": True, "result": "Closing the Living Room Large Window blind."})
        self.assertEqual(self.call("set_blinds", {"action": "open", "blinds": "Office Large blinds"})["result"],
                         "Opening the Office Large Window blind.")
        self.assertEqual(self.moved(), [("close_cover", "cover.living_room_large_window_shade", None),
                                        ("open_cover", "cover.office_large_window_shades", None)])

    def test_a_room_moves_its_blinds(self):
        self.assertEqual(self.call("set_blinds", {"action": "close", "blinds": "all the kitchen blinds"})["result"],
                         "Closing the Kitchen Left Window and Kitchen Right Window blinds.")
        self.assertEqual([e for _, e, _ in self.moved()],
                         ["cover.kitchen_left_window", "cover.kitchen_right_window"])

    def test_several_targets_in_one_call(self):
        result = self.call("set_blinds", {"action": "open", "blinds": "office small, kitchen left and the bbq deck"})
        self.assertEqual(result["result"],
                         "Opening the Kitchen Left Window, Office Small Window and BBQ Deck Roller Shade.")
        self.assertEqual([e for _, e, _ in self.moved()],
                         ["cover.kitchen_left_window", "cover.office_small_window", "cover.bbq_deck_roller_shade"])

    def test_position(self):
        result = self.call("set_blinds", {"action": "position", "position": 50, "blinds": "living room"})
        self.assertEqual(result["result"],
                         "Setting the Living Room Large Window and Living Room Small Window blinds to 50% open.")
        self.assertEqual(self.moved(), [
            ("set_cover_position", "cover.living_room_large_window_shade", {"position": 50}),
            ("set_cover_position", "cover.living_room_small_window", {"position": 50}),
        ])
        from device_control.assistant import NO_POSITION
        self.assertEqual(self.call("set_blinds", {"action": "position", "blinds": "kitchen"}),
                         {"ok": False, "error": NO_POSITION})
        self.assertFalse(self.call("set_blinds", {"action": "position", "position": 101, "blinds": "kitchen"})["ok"])
        self.assertEqual(len(self.moved()), 2)

    def test_floors_and_everything(self):
        self.assertEqual(self.call("set_blinds", {"action": "close", "blinds": "upstairs"})["result"],
                         "Closing 6 blinds on the Upper Floor.")
        self.broker.calls.clear()
        self.assertEqual(self.call("set_blinds", {"action": "stop", "blinds": "all"})["result"],
                         "Stopping all the blinds.")
        moved = [e for _, e, _ in self.moved()]
        # The deck's group cover moves the deck shades, so they aren't called one by one.
        self.assertIn("cover.all_deck_roller_shades", moved)
        self.assertNotIn("cover.left_deck_roller_shade", moved)
        self.assertEqual(len(moved), 18)
        self.broker.calls.clear()
        self.assertEqual(self.call("set_blinds", {"action": "close", "blinds": "deck"})["result"],
                         "Closing all the Deck Roller Shades.")

    def test_ambiguous_room_asks_and_moves_nothing(self):
        answer = self.call("set_blinds", {"action": "close", "blinds": "master bedroom"})
        self.assertFalse(answer["ok"])
        self.assertIn("more than one floor", answer["error"])
        self.assertIn("Basement", answer["error"])
        self.assertIn("Upper Floor", answer["error"])
        self.assertEqual(self.moved(), [])
        self.assertTrue(self.call("set_blinds", {"action": "close", "blinds": "upstairs master bedroom"})["ok"])
        self.assertEqual(len(self.moved()), 6)

    def test_unknown_name_lists_floors_and_blinds(self):
        answer = self.call("set_blinds", {"action": "open", "blinds": "garage door"})
        self.assertFalse(answer["ok"])
        self.assertIn("no blinds called 'garage door'", answer["error"])
        self.assertIn("Main Floor", answer["error"])
        self.assertIn("Kitchen Left Window", answer["error"])
        answer = self.call("set_blinds", {"action": "open", "blinds": "kitchen and garage"})
        self.assertIn("no blinds called 'garage'", answer["error"])
        self.assertEqual(self.moved(), [])

    def test_list_blinds(self):
        result = self.call("list_blinds", {"blinds": "great room"})["result"]
        self.assertEqual(result, "Main Floor: Kitchen Left Window open, Kitchen Right Window 40% open, "
                                 "Living Room Large Window closing, Living Room Small Window closed.")
        full = self.call("list_blinds")["result"]
        self.assertTrue(full.startswith("Basement: Game Area Small Window unknown"))
        self.assertIn("Office Large Window closed", full)
        self.assertIn("Deck / Exterior: BBQ Deck Roller Shade unknown", full)
        self.assertNotIn("All Deck", full)
        self.states["cover.kitchen_left_window"] = {"state": "closed", "attributes": {"current_position": 0}}
        self.states["cover.kitchen_right_window"] = {"state": "closed", "attributes": {}}
        self.assertEqual(self.call("list_blinds", {"blinds": "kitchen"})["result"],
                         "All closed. Main Floor: Kitchen Left Window closed, Kitchen Right Window closed.")

    def test_partial_failure_is_reported(self):
        self.failing = {"cover.kitchen_right_window"}
        self.assertEqual(self.call("set_blinds", {"action": "open", "blinds": "kitchen"})["result"],
                         "Opening the Kitchen Left Window blind. The Kitchen Right Window blind didn't respond.")
        self.failing = {"cover.kitchen_left_window", "cover.kitchen_right_window"}
        self.assertEqual(self.call("set_blinds", {"action": "open", "blinds": "kitchen"}),
                         {"ok": False, "error": "Home Assistant couldn't move the Kitchen Left Window and "
                                                "Kitchen Right Window blinds."})

    def test_home_assistant_down(self):
        from device_control import assistant
        self.broker.grants = ["settings.get", "tools.*"]  # every HA call is refused
        self.assertEqual([t.id for t in assistant.tools()][2:4], ["list_blinds", "set_blinds"])
        self.assertEqual(self.call("list_blinds"), {"ok": False, "error": assistant.BLINDS_DOWN})
        self.assertEqual(self.call("set_blinds", {"action": "close", "blinds": "kitchen"}),
                         {"ok": False, "error": assistant.BLINDS_DOWN})
        self.broker.grants = ["settings.get", "ha.get_entity_states", "tools.*"]
        self.states = {}  # HA answers with nothing
        self.assertEqual(self.call("list_blinds"), {"ok": False, "error": assistant.BLINDS_DOWN})


class AssistantLightToolTests(TestCase):
    """The assistant's light tools: rooms, generic names, floors, brightness, ambiguity, HA down."""

    def setUp(self):
        from bdh_sdk import Stay
        from bdh_sdk.testing import FakeBroker
        from device_control import lights

        self.broker = FakeBroker(grants=("settings.get", "ha.get_all_states", "ha.get_entity_states",
                                         "ha.call_service", "tools.*"),
                                 install=True, app_id="device_control")
        self.broker.start()
        self.addCleanup(self.broker.stop)
        self.broker.stay = Stay(guest="Smith")
        self.broker.on("ha.get_all_states", lambda p: [])
        dims = {"supported_color_modes": ["brightness"]}
        self.states = {d["entity_id"]: {"state": "off", "attributes": dict(dims)} for d in lights.lights()}
        self.states["light.hot_tub_light"]["attributes"] = {"supported_color_modes": ["onoff"]}
        self.states["switch.exterior_lower_deck_sconces"]["attributes"] = {}
        self.broker.on("ha.get_entity_states",
                       lambda p: {eid: dict(self.states[eid], entity_id=eid)
                                  for eid in p["entity_ids"] if eid in self.states})
        self.failing = set()
        self.broker.on("ha.call_service",
                       lambda p: [False, "boom"] if p["entity_id"] in self.failing else [True, None])

    def turn_on(self, *entity_ids, brightness=255):
        for eid in entity_ids:
            self.states[eid] = {"state": "on", "attributes": {"brightness": brightness,
                                                              "supported_color_modes": ["brightness"]}}

    def call(self, name, args=None, mode="guest"):
        from bdh_sdk import tools as sdk_tools
        from device_control import assistant

        self.broker.assistant_tools.clear()
        for tool in assistant.tools(mode=mode):
            self.broker.add_tool(tool, lambda a, t=tool.id: assistant.run_tool(t, a, mode=mode))
        return sdk_tools.call_tool(sdk_tools.open_session(), name, args)

    def switched(self):
        return [(c["domain"], c["service"], c["entity_id"], c.get("extra_data"))
                for c in self.broker.ops("ha.call_service")]

    def test_every_mode_gets_the_light_tools(self):
        from bdh_sdk import ALL_MODES
        from device_control import assistant
        for mode in sorted(ALL_MODES):
            with self.subTest(mode=mode):
                tools = {t.id: t for t in assistant.tools(mode=mode)}
                self.assertEqual(tools["list_lights"].modes, ALL_MODES)
                self.assertTrue(tools["list_lights"].readonly)
                self.assertEqual(tools["set_lights"].modes, ALL_MODES)
                self.assertFalse(tools["set_lights"].readonly)
                self.assertEqual(tools["set_lights"].params["required"], ["action", "lights"])
                self.assertIn("set_lights", tools["activate_scene"].description)

    def test_every_light_matches_its_own_name_with_or_without_device_words(self):
        # Regression (fireplace bug class): normalise both sides, so "lights"/"lamp"
        # on the request or on the name never stops a match.
        from device_control import lights
        labels = [d["label"] for d in lights.lights()]
        self.assertEqual(len(labels), len(set(labels)))
        for d in lights.lights():
            base = d["label"]
            for word in (" Lights", " Light", " Lamp"):
                base = base.removesuffix(word)
            for text in (d["label"], f"the {d['label']} lights", d["label"].lower(), base,
                         f"{base} light", f"{base} lamp", f"  the  {base.upper()}  "):
                with self.subTest(text=text):
                    self.assertEqual([x["entity_id"] for x in lights.resolve(text)], [d["entity_id"]])

    def test_a_room_switches_all_its_lights(self):
        self.assertEqual(self.call("set_lights", {"action": "off", "lights": "living room lights"}),
                         {"ok": True, "result": "The Living Room Main Lights are off."})
        self.assertEqual(self.call("set_lights", {"action": "off", "lights": "the kitchen lights"})["result"],
                         "The Kitchen lights are off.")
        self.assertEqual(self.switched(), [
            ("light", "turn_off", "light.living_room_main_lights", None),
            ("light", "turn_off", "light.kitchen_main_lights", None),
            ("light", "turn_off", "light.kitchen_island_pendants", None),
            ("light", "turn_off", "light.kitchen_shelf_lights", None),
        ])

    def test_generic_names_need_a_room(self):
        self.assertEqual(self.call("set_lights", {"action": "on", "lights": "kitchen island pendants"})["result"],
                         "The Kitchen Island Pendants are on.")
        self.assertEqual(self.call("set_lights", {"action": "on", "lights": "office main light"})["result"],
                         "The Office Main Lights are on.")
        answer = self.call("set_lights", {"action": "on", "lights": "main lights"})
        self.assertFalse(answer["ok"])
        self.assertIn("more than one floor", answer["error"])
        self.assertIn("Living Room Main Lights", answer["error"])
        self.assertEqual([e for _, _, e, _ in self.switched()],
                         ["light.kitchen_island_pendants", "light.office_main_lights"])

    def test_floors_and_everything(self):
        self.assertEqual(self.call("set_lights", {"action": "off", "lights": "all the lights upstairs"})["result"],
                         "The Upper Floor lights are off.")
        self.assertEqual(len(self.switched()), 10)
        self.broker.calls.clear()
        self.assertEqual(self.call("set_lights", {"action": "off", "lights": "all"})["result"],
                         "All the lights are off.")
        switched = self.switched()
        self.assertEqual(len(switched), 49)
        self.assertIn(("switch", "turn_off", "switch.exterior_lower_deck_sconces", None), switched)
        self.broker.calls.clear()
        self.assertEqual(self.call("set_lights", {"action": "on", "lights": "basement stairs"})["result"],
                         "The Basement Stairs lights are on.")
        self.assertEqual([e for _, _, e, _ in self.switched()],
                         ["light.stairs_downstairs_sconce_lights", "light.stairs_lower_step_lights"])

    def test_brightness(self):
        self.assertEqual(self.call("set_lights", {"action": "brightness", "brightness": 30,
                                                  "lights": "dining room chandelier"})["result"],
                         "The Dining Room Chandelier is at 30%.")
        self.assertEqual(self.call("set_lights", {"action": "on", "brightness": 50,
                                                  "lights": "hot tub and deck"})["result"],
                         "The Deck lights are at 50%. The Hot Tub Light can't dim, so it is just on.")
        self.assertEqual(self.call("set_lights", {"action": "brightness", "brightness": 0,
                                                  "lights": "office floor lamp"})["result"],
                         "The Office Floor Lamp is off.")
        self.assertEqual(self.switched(), [
            ("light", "turn_on", "light.dining_room_chandelier", {"brightness_pct": 30}),
            ("light", "turn_on", "light.exterior_deck_ceiling_lights", {"brightness_pct": 50}),
            ("light", "turn_on", "light.exterior_deck_sconce_lights", {"brightness_pct": 50}),
            ("light", "turn_on", "light.hot_tub_light", None),
            ("light", "turn_off", "light.office_table_lamp", None),
        ])
        from device_control.assistant import NO_BRIGHTNESS
        self.assertEqual(self.call("set_lights", {"action": "brightness", "lights": "kitchen"}),
                         {"ok": False, "error": NO_BRIGHTNESS})
        self.assertFalse(self.call("set_lights", {"action": "brightness", "brightness": 101, "lights": "kitchen"})["ok"])
        self.assertEqual(len(self.switched()), 5)

    def test_ambiguous_room_asks_and_switches_nothing(self):
        answer = self.call("set_lights", {"action": "on", "lights": "stairs light"})
        self.assertFalse(answer["ok"])
        for floor in ("Upper Floor", "Main Floor", "Basement"):
            self.assertIn(floor, answer["error"])
        self.turn_on("light.stairs_upper_step_lights", "light.stairs_lower_step_lights")
        self.assertIn("more than one floor", self.call("set_lights", {"action": "off", "lights": "stairs"})["error"])
        self.assertEqual(self.switched(), [])
        self.assertEqual(self.call("set_lights", {"action": "off", "lights": "all the stairs lights"})["result"],
                         "The Stairs lights are off.")
        self.assertEqual(len(self.switched()), 5)

    def test_turning_off_an_ambiguous_light_picks_the_one_that_is_on(self):
        # "There's another light on the stairs. Can you turn that one off?"
        self.turn_on("light.stairs_screen_accent_lights")
        self.assertEqual(self.call("set_lights", {"action": "off", "lights": "the stairs light"})["result"],
                         "The Stairs Screen Accent is off.")
        self.assertEqual(self.switched(), [("light", "turn_off", "light.stairs_screen_accent_lights", None)])

    def test_unknown_name_lists_floors_and_rooms(self):
        answer = self.call("set_lights", {"action": "off", "lights": "attic"})
        self.assertFalse(answer["ok"])
        self.assertIn("no lights called 'attic'", answer["error"])
        self.assertIn("Main Floor", answer["error"])
        self.assertIn("Garage", answer["error"])
        self.assertIn("Living Room", answer["error"])
        self.assertIn("no lights called 'attic'",
                      self.call("set_lights", {"action": "off", "lights": "kitchen and attic"})["error"])
        self.assertEqual(self.switched(), [])

    def test_garage_lights(self):
        # The Garage tab's lights (one is a switch) are lights to the assistant too.
        self.assertEqual(self.call("set_lights", {"action": "on", "lights": "garage lights"})["result"],
                         "The Garage lights are on.")
        self.assertEqual(self.switched(), [("switch", "turn_on", "switch.garage_main_lights", None),
                                           ("light", "turn_on", "light.garage_storage_room_main_lights", None)])
        self.states["switch.garage_main_lights"] = {"state": "on", "attributes": {}}
        self.assertEqual(self.call("list_lights", {"lights": "garage"})["result"],
                         "Garage: Garage Main Lights on, Garage Storage Room Lights off.")

    def test_list_lights(self):
        self.assertEqual(self.call("list_lights")["result"], "All off.")
        self.turn_on("light.living_room_main_lights", brightness=102)
        self.turn_on("light.master_bedroom_chandelier")
        self.assertEqual(self.call("list_lights")["result"],
                         "2 of 49 on. Upper Floor: Master Bedroom Chandelier on at 100%. "
                         "Main Floor: Living Room Main Lights on at 40%. The rest are off.")
        self.assertEqual(self.call("list_lights", {"lights": "living room"})["result"],
                         "Living Room Main Lights: on at 40%.")
        self.assertEqual(self.call("list_lights", {"lights": "kitchen"})["result"],
                         "All off.")
        self.turn_on("light.kitchen_island_pendants")
        self.assertEqual(self.call("list_lights", {"lights": "kitchen"})["result"],
                         "Main Floor: Kitchen Main Lights off, Kitchen Island Pendants on at 100%, "
                         "Kitchen Shelf Lights off.")
        self.assertEqual(self.switched(), [])

    def test_partial_failure_is_reported(self):
        self.failing = {"light.kitchen_shelf_lights"}
        self.assertEqual(self.call("set_lights", {"action": "off", "lights": "kitchen"})["result"],
                         "The Kitchen Main Lights and Kitchen Island Pendants are off. "
                         "The Kitchen Shelf Lights didn't respond.")
        self.failing = {"light.living_room_main_lights"}
        self.assertEqual(self.call("set_lights", {"action": "off", "lights": "living room"}),
                         {"ok": False, "error": "Home Assistant couldn't switch the Living Room Main Lights."})

    def test_home_assistant_down(self):
        from device_control import assistant
        self.broker.grants = ["settings.get", "tools.*"]  # every HA call is refused
        self.assertEqual([t.id for t in assistant.tools()][4:6], ["list_lights", "set_lights"])
        self.assertEqual(self.call("list_lights"), {"ok": False, "error": assistant.LIGHTS_DOWN})
        self.assertEqual(self.call("set_lights", {"action": "off", "lights": "kitchen"}),
                         {"ok": False, "error": assistant.LIGHTS_DOWN})
        self.broker.grants = ["settings.get", "ha.get_entity_states", "tools.*"]
        self.states = {}  # HA answers with nothing
        self.assertEqual(self.call("list_lights"), {"ok": False, "error": assistant.LIGHTS_DOWN})


class AssistantCoverageTests(TestCase):
    """Regression for the bug class "it's on the Controls page but the assistant can't reach it"
    ("Turn on the deck heater" -> "I can't control the deck heater from this screen")."""

    def catalogs(self):
        from device_control import appliances, blinds, lights
        return {"set_lights": lights.CATALOG, "set_blinds": blinds.CATALOG,
                "set_heaters_fans": appliances.CATALOG}

    def test_every_controls_device_is_reachable_by_a_tool_or_deliberately_excluded(self):
        from bdh_sdk import ALL_MODES
        from device_control import assistant
        catalogs = self.catalogs()
        with patch("device_control.scenes.get_all_states", return_value=[]):
            offered = {t.id: t for t in assistant.tools(mode="guest")}
        for tab in TABS:
            for group, devices in tab["devices"].items():
                for dev in devices:
                    eid = dev["entity_id"]
                    with self.subTest(tab=tab["key"], entity_id=eid):
                        if eid in assistant.NOT_FOR_ASSISTANT:
                            continue
                        reach = [(tool, cat) for tool, cat in catalogs.items()
                                 if any(d["entity_id"] == eid for d in cat.items())]
                        self.assertEqual(len(reach), 1,
                                         f"{eid} ({dev['name']}, {tab['label']} tab) is on the Controls page but "
                                         "no assistant tool reaches it: add it to a tool's catalog or, if guests "
                                         "must never switch it, to assistant.NOT_FOR_ASSISTANT")
                        tool, cat = reach[0]
                        self.assertIn(tool, offered)
                        self.assertEqual(offered[tool].modes, ALL_MODES)
                        item = next(d for d in cat.items() if d["entity_id"] == eid)
                        for text in (item["label"], dev["name"]):
                            found = [d["entity_id"] for d in cat.resolve(text, strict=False)]
                            self.assertIn(eid, found, f"{text!r} doesn't find {eid}")
                        self.assertEqual([d["entity_id"] for d in cat.resolve(item["label"])], [eid])

    def test_excluded_devices_are_on_a_tab_and_out_of_every_tool(self):
        from device_control import assistant
        self.assertLessEqual(assistant.NOT_FOR_ASSISTANT, get_all_entity_ids())
        excluded_tabs = {tab["key"] for tab in TABS for devs in tab["devices"].values() for d in devs
                         if d["entity_id"] in assistant.NOT_FOR_ASSISTANT}
        self.assertEqual(excluded_tabs, {"tvs", "sonos"})
        for tool, cat in self.catalogs().items():
            with self.subTest(tool=tool):
                self.assertFalse({d["entity_id"] for d in cat.items()} & assistant.NOT_FOR_ASSISTANT)
                for text in ("TV power socket", "Sonos Arc Ultra", "deck sonos amp", "hot tub sonos amp"):
                    found = []
                    try:
                        found = cat.resolve(text, strict=False)
                    except LookupError:
                        pass
                    self.assertFalse({d["entity_id"] for d in found} & assistant.NOT_FOR_ASSISTANT)


class AssistantHeaterFanToolTests(TestCase):
    """The deck heaters and exhaust fans: names, auto-off, status, HA down."""

    HEATERS = "switch.patio_deck_heaters"

    def setUp(self):
        import datetime as dt
        from zoneinfo import ZoneInfo

        from bdh_sdk import Stay
        from bdh_sdk.testing import FakeBroker
        from device_control import appliances
        appliances._reset()  # a deadline a test left unsaved stays in memory
        self.addCleanup(appliances._reset)
        from device_control import appliances

        self.broker = FakeBroker(grants=("settings.get", "ha.get_all_states", "ha.get_entity_states",
                                         "ha.call_service", "tools.*", "state.*"),
                                 install=True, app_id="device_control")
        self.broker.start()
        self.addCleanup(self.broker.stop)
        self.broker.stay = Stay(guest="Smith")
        self.broker.on("ha.get_all_states", lambda p: [])
        self.states = {d["entity_id"]: {"state": "off", "attributes": {}} for d in appliances.devices()}
        self.broker.on("ha.get_entity_states",
                       lambda p: {eid: dict(self.states[eid], entity_id=eid)
                                  for eid in p["entity_ids"] if eid in self.states})
        self.failing = set()

        def ha_call(p):  # HA's state follows a switch it takes (the worker's safety net reads it)
            if p["entity_id"] in self.failing:
                return [False, "boom"]
            if p["entity_id"] in self.states and p["service"] in ("turn_on", "turn_off"):
                self.states[p["entity_id"]] = {"state": p["service"][5:], "attributes": {}}
            return [True, None]
        self.broker.on("ha.call_service", ha_call)
        appliances.cancel_off(self.HEATERS)
        self.addCleanup(appliances.cancel_off, self.HEATERS)
        self.now = dt.datetime(2026, 11, 27, 19, 40, tzinfo=ZoneInfo("America/Vancouver"))
        tz = override_settings(TIME_ZONE="America/Vancouver", USE_TZ=True)
        tz.enable()
        self.addCleanup(tz.disable)
        clock = patch("django.utils.timezone.now", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def call(self, name, args=None, mode="guest"):
        from bdh_sdk import tools as sdk_tools
        from device_control import assistant

        self.broker.assistant_tools.clear()
        for tool in assistant.tools(mode=mode):
            self.broker.add_tool(tool, lambda a, t=tool.id: assistant.run_tool(t, a, mode=mode))
        return sdk_tools.call_tool(sdk_tools.open_session(), name, args)

    def switched(self):
        return [(c["domain"], c["service"], c["entity_id"]) for c in self.broker.ops("ha.call_service")]

    def pending(self):
        from device_control import appliances
        return {eid: at.isoformat() for eid, at in appliances.pending().items()}

    def test_every_mode_gets_the_tools(self):
        from bdh_sdk import ALL_MODES
        from device_control import assistant
        for mode in sorted(ALL_MODES):
            with self.subTest(mode=mode):
                tools = {t.id: t for t in assistant.tools(mode=mode)}
                self.assertEqual(tools["list_heaters_fans"].modes, ALL_MODES)
                self.assertTrue(tools["list_heaters_fans"].readonly)
                self.assertEqual(tools["set_heaters_fans"].modes, ALL_MODES)
                self.assertFalse(tools["set_heaters_fans"].readonly)
                self.assertEqual(tools["set_heaters_fans"].params["required"], ["action", "devices"])
                description = tools["set_heaters_fans"].description
                for words in ("deck heaters", "patio", "outdoor", "exhaust fan", "bathroom"):
                    self.assertIn(words, description)
                names = tools["set_heaters_fans"].params["properties"]["devices"]["description"]
                for name in ("Deck Heaters", "Powder Room Exhaust Fan", "Basement Master Ensuite Exhaust Fan"):
                    self.assertIn(name, names)
                if mode == "admin":
                    self.assertNotIn("switch themselves off", description)
                else:
                    self.assertIn("switch themselves off after 2 hours", description)

    def test_deck_heaters_by_any_name(self):
        for text in ("deck heater", "the deck heaters", "patio heaters", "outdoor heaters", "outside heater",
                     "heaters", "the heater on the deck", "Deck Heaters", "patio heat"):
            with self.subTest(text=text):
                self.broker.calls.clear()
                answer = self.call("set_heaters_fans", {"action": "on", "devices": text})
                self.assertTrue(answer["ok"], answer)
                self.assertEqual(self.switched(), [("switch", "turn_on", self.HEATERS)])

    def test_guest_turning_heaters_on_schedules_auto_off(self):
        import datetime as dt

        from device_control import worker
        for mode in ("guest",):
            with self.subTest(mode=mode):
                from device_control import appliances
                appliances.cancel_off(self.HEATERS)
                self.assertEqual(self.call("set_heaters_fans", {"action": "on", "devices": "deck heaters"},
                                           mode=mode),
                                 {"ok": True, "result": "The Deck Heaters are on; they'll turn off at 9:40 PM."})
                self.assertEqual(self.pending(), {self.HEATERS: (self.now + dt.timedelta(hours=2)).isoformat()})
        self.states[self.HEATERS] = {"state": "on", "attributes": {}}
        self.assertEqual(self.call("list_heaters_fans", {"devices": "deck heaters"})["result"],
                         "Deck Heaters: on until 9:40 PM.")
        self.broker.calls.clear()
        import datetime as dt
        self.now += dt.timedelta(minutes=119)
        self.assertEqual(worker.tick(), [])
        self.now += dt.timedelta(minutes=1)
        self.failing = {self.HEATERS}
        self.assertEqual(worker.tick(), [])  # HA refused: kept, retried next tick
        self.assertEqual(list(self.pending()), [self.HEATERS])
        self.failing = set()
        self.assertEqual(worker.tick(), [self.HEATERS])
        self.assertEqual(self.switched(), [("switch", "turn_off", self.HEATERS)] * 2)
        self.assertEqual(self.pending(), {})

    def test_admin_has_no_auto_off_and_clears_a_guest_one(self):
        self.call("set_heaters_fans", {"action": "on", "devices": "deck heaters"})
        self.assertEqual(list(self.pending()), [self.HEATERS])
        self.assertEqual(self.call("set_heaters_fans", {"action": "on", "devices": "deck heaters"}, mode="admin"),
                         {"ok": True, "result": "The Deck Heaters are on."})
        self.assertEqual(self.pending(), {})

    def test_turning_off_cancels_the_auto_off(self):
        self.call("set_heaters_fans", {"action": "on", "devices": "patio heaters"})
        self.assertEqual(self.call("set_heaters_fans", {"action": "off", "devices": "patio heaters"})["result"],
                         "The Deck Heaters are off.")
        self.assertEqual(self.pending(), {})

    def test_auto_off_setting(self):
        self.broker.settings[("device_control", "heater_auto_off_minutes")] = 45
        self.assertEqual(self.call("set_heaters_fans", {"action": "on", "devices": "heaters"})["result"],
                         "The Deck Heaters are on; they'll turn off at 8:25 PM.")

    def test_auto_off_disabled(self):
        self.broker.settings[("device_control", "heater_auto_off_minutes")] = 0
        self.assertEqual(self.call("set_heaters_fans", {"action": "on", "devices": "heaters"})["result"],
                         "The Deck Heaters are on.")
        self.assertEqual(self.pending(), {})

    def tile(self, action, admin=False):
        """The Deck tab tile's toggle (device_control_action), as a guest or an admin."""
        if admin:
            from django.contrib.auth import get_user_model
            user = get_user_model().objects.create_user("tile_admin", password="x", is_staff=True)
            self.client.force_login(user)
        def taken(domain, service, entity_id, *a, **kw):  # HA's state follows (the worker reads it)
            self.states[entity_id] = {"state": service[5:], "attributes": {}}
            return True, None
        with patch("device_control.views.call_service", side_effect=taken) as call:
            response = self.client.post(reverse("device_control_action"),
                                        data=json.dumps({"entity_id": self.HEATERS, "action": action,
                                                         "type": "switch"}),
                                        content_type="application/json")
        if admin:
            self.client.logout()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(call.call_args.args[:3], ("switch", "turn_" + action, self.HEATERS))
        return response.json()

    def tile_states(self):
        response = self.client.get(reverse("device_control_states"))
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_tile_on_schedules_the_auto_off(self):
        """#76: the Deck tab tile gets the voice rule. A guest turning the
        heaters on starts the countdown, the tile says when, and the worker
        turns them off when it's due."""
        import datetime as dt

        from device_control import worker
        self.assertEqual(self.tile("on").get("off_at"), "9:40 PM")
        self.assertEqual(self.pending(), {self.HEATERS: (self.now + dt.timedelta(hours=2)).isoformat()})
        self.states[self.HEATERS] = {"state": "on", "attributes": {}}
        self.assertEqual(self.tile_states()[self.HEATERS]["off_at"], "9:40 PM")
        # One wording for every screen, from the server (appliances.until).
        self.assertEqual(self.tile_states()[self.HEATERS]["until"], "On until 9:40 PM")
        self.broker.calls.clear()
        self.now += dt.timedelta(minutes=119)
        self.assertEqual(worker.tick(), [])
        self.now += dt.timedelta(minutes=1)
        self.assertEqual(worker.tick(), [self.HEATERS])
        self.assertEqual(self.switched(), [("switch", "turn_off", self.HEATERS)])
        self.assertEqual(self.pending(), {})

    def test_tile_on_again_restarts_the_countdown(self):
        import datetime as dt
        self.tile("on")
        self.now += dt.timedelta(minutes=30)
        self.assertEqual(self.tile("on").get("off_at"), "10:10 PM")
        self.assertEqual(self.pending(), {self.HEATERS: (self.now + dt.timedelta(hours=2)).isoformat()})

    def test_tile_off_cancels_the_auto_off(self):
        for start in ("voice", "tile"):
            with self.subTest(start=start):
                if start == "voice":
                    self.call("set_heaters_fans", {"action": "on", "devices": "deck heaters"})
                else:
                    self.tile("on")
                self.assertEqual(list(self.pending()), [self.HEATERS])
                self.assertNotIn("off_at", self.tile("off"))
                self.assertEqual(self.pending(), {})

    def test_admin_tile_is_exempt_and_clears_a_guest_auto_off(self):
        """Same rule as voice: an admin's on has no auto-off, and replaces a guest's."""
        self.tile("on")
        self.assertEqual(list(self.pending()), [self.HEATERS])
        self.assertNotIn("off_at", self.tile("on", admin=True))
        self.assertEqual(self.pending(), {})
        self.states[self.HEATERS] = {"state": "on", "attributes": {}}
        self.assertNotIn("off_at", self.tile_states()[self.HEATERS])

    def test_tile_auto_off_disabled(self):
        self.broker.settings[("device_control", "heater_auto_off_minutes")] = 0
        self.assertNotIn("off_at", self.tile("on"))
        self.assertEqual(self.pending(), {})
        self.states[self.HEATERS] = {"state": "on", "attributes": {}}
        self.assertNotIn("off_at", self.tile_states()[self.HEATERS])

    def test_tile_shows_the_time_only_while_on_and_pending(self):
        self.broker.settings[("device_control", "heater_auto_off_minutes")] = 45
        self.tile("on")
        self.states[self.HEATERS] = {"state": "on", "attributes": {}}
        self.states["switch.powder_room_exhaust_fan"] = {"state": "on", "attributes": {}}
        states = self.tile_states()
        self.assertEqual(states[self.HEATERS]["off_at"], "8:25 PM")
        self.assertNotIn("off_at", states["switch.powder_room_exhaust_fan"])  # fans have no auto-off
        # Turned off at the switch (or by HA's own automation): no time shown.
        self.states[self.HEATERS] = {"state": "off", "attributes": {}}
        self.assertNotIn("off_at", self.tile_states()[self.HEATERS])

    def test_tile_toggle_is_refused_for_the_heaters(self):
        """#76 review: a toggle can't start or clear the auto-off (its
        direction isn't known), so the heaters' tile route takes on/off only.
        Other switches still toggle."""
        with patch("device_control.views.call_service", return_value=(True, None)) as call:
            r = self.client.post(reverse("device_control_action"),
                                 data=json.dumps({"entity_id": self.HEATERS, "action": "toggle",
                                                  "type": "switch"}),
                                 content_type="application/json")
            self.assertEqual(r.status_code, 400)
            call.assert_not_called()
            r = self.client.post(reverse("device_control_action"),
                                 data=json.dumps({"entity_id": "switch.powder_room_exhaust_fan",
                                                  "action": "toggle", "type": "switch"}),
                                 content_type="application/json")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(call.call_args.args[:3], ("switch", "toggle", "switch.powder_room_exhaust_fan"))
        self.assertEqual(self.pending(), {})

    def test_tile_on_without_a_saved_auto_off_is_turned_off_again(self):
        """#76 review: if the deadline can't be saved (retried once), a
        guest's on isn't reported done: the heaters go off again and the
        tile fails. If even that off fails, the answer says they're on."""
        from device_control import appliances
        body = json.dumps({"entity_id": self.HEATERS, "action": "on", "type": "switch"})
        with patch("device_control.appliances._save", side_effect=RuntimeError("state store down")) as save, \
                patch("device_control.views.call_service", return_value=(True, None)) as call:
            r = self.client.post(reverse("device_control_action"), data=body, content_type="application/json")
            self.assertEqual(r.status_code, 500)
            self.assertEqual(r.json(), {"ok": False, "error": "Couldn't start the auto-off timer, so they're off again. Try again in a minute.", "on": False})
            self.assertEqual([c.args[:3] for c in call.call_args_list],
                             [("switch", "turn_on", self.HEATERS), ("switch", "turn_off", self.HEATERS)])
            self.assertEqual(save.call_count, 2)
            call.reset_mock()
            call.side_effect = [(True, None), (False, "boom")]
            r = self.client.post(reverse("device_control_action"), data=body, content_type="application/json")
            self.assertEqual(r.status_code, 500)
            # Still on, its deadline kept in memory: the tile keeps the time.
            self.assertEqual(r.json(), {"ok": False, "on": True, "off_at": "9:40 PM", "until": "On until 9:40 PM",
                                        "error": "They're on and should still turn off at 9:40 PM, but the "
                                                 "auto-off timer couldn't be saved. To be sure, please turn "
                                                 "them off when you're done."})
        # Voice says so too, and doesn't claim a time.
        with patch("device_control.appliances._save", side_effect=RuntimeError("state store down")):
            answer = self.call("set_heaters_fans", {"action": "on", "devices": "deck heaters"})
        self.assertEqual(answer, {"ok": False, "error": "I couldn't start the auto-off timer for the Deck Heaters, "
                                                        "so I turned them off again. Try again in a minute."})
        self.assertEqual(self.switched()[-2:], [("switch", "turn_on", self.HEATERS),
                                                ("switch", "turn_off", self.HEATERS)])

    def test_voice_says_when_heaters_are_left_on_with_no_timer(self):
        """#76 review: the off after a failed save failed too. Voice tells the
        guest to turn them off, alone and alongside a fan that worked."""
        self.broker.on("ha.call_service",
                       lambda p: [False, "boom"] if p["service"] == "turn_off" else [True, None])
        warning = ("The Deck Heaters are on and should turn off on their own at 9:40 PM, but I couldn't save "
                   "the auto-off timer. To be sure, please turn them off when you're done.")
        with patch("device_control.appliances._save", side_effect=RuntimeError("state store down")):
            self.assertEqual(self.call("set_heaters_fans", {"action": "on", "devices": "deck heaters"}),
                             {"ok": False, "error": warning})
            answer = self.call("set_heaters_fans", {"action": "on",
                                                    "devices": "deck heaters and powder room exhaust fan"})
        self.assertEqual(answer, {"ok": True, "result": "The Powder Room Exhaust Fan is on. " + warning})

    def test_still_on_copy_by_number_and_time(self):
        """#76 UX: heaters left on with their timer unsaved. The tile and plan
        line and voice say when they should still go off (or "on their own"
        with no time), in the singular for one device, and ask the guest to
        be sure."""
        import datetime as dt

        from device_control import appliances, assistant
        at = dt.datetime(2026, 11, 27, 20, 25, tzinfo=self.now.tzinfo)
        code = appliances.NO_TIMER_STILL_ON
        tail = "but the auto-off timer couldn't be saved. To be sure, please turn %s off when you're done."
        self.assertEqual(appliances.timer_message(code, self.HEATERS, at),
                         "They're on and should still turn off at 8:25 PM, " + tail % "them")
        self.assertEqual(appliances.timer_message(code, self.HEATERS),
                         "They're on and should still turn off on their own, " + tail % "them")
        with patch("device_control.appliances.plural", return_value=False):
            self.assertEqual(appliances.timer_message(code, self.HEATERS, at),
                             "It's on and should still turn off at 8:25 PM, " + tail % "it")
            self.assertEqual(appliances.timer_message(code, self.HEATERS),
                             "It's on and should still turn off on its own, " + tail % "it")
        self.assertTrue(appliances.plural(self.HEATERS))
        heaters = appliances.resolve("deck heaters")
        one = [dict(heaters[0], label="Deck Heater")]
        said = "but I couldn't save the auto-off timer. To be sure, please turn %s off when you're done."
        self.assertEqual(assistant._timer_text(code, heaters, at),
                         "The Deck Heaters are on and should turn off on their own at 8:25 PM, " + said % "them")
        self.assertEqual(assistant._timer_text(code, heaters),
                         "The Deck Heaters are on and should turn off on their own, " + said % "them")
        self.assertEqual(assistant._timer_text(code, one, at),
                         "The Deck Heater is on and should turn off on its own at 8:25 PM, " + said % "it")
        self.assertEqual(assistant._timer_text(code, one),
                         "The Deck Heater is on and should turn off on its own, " + said % "it")

    def test_timer_errors_are_matched_by_code_not_text(self):
        """#76 lead: the tile and voice tell a timer error by its code. Other
        wording for the same code is still one (on, with its time); an HA
        error that happens to read like one isn't."""
        from device_control import appliances
        body = json.dumps({"entity_id": self.HEATERS, "action": "on", "type": "switch"})
        with patch("device_control.appliances._save", side_effect=RuntimeError("state store down")), \
                patch("device_control.appliances.timer_message", return_value="Reworded."), \
                patch("device_control.views.call_service", side_effect=[(True, None), (False, "boom")]):
            r = self.client.post(reverse("device_control_action"), data=body, content_type="application/json")
        self.assertEqual(r.status_code, 500)
        self.assertEqual(r.json(), {"ok": False, "error": "Reworded.", "on": True,
                                    "off_at": "9:40 PM", "until": "On until 9:40 PM"})
        appliances._reset()
        lookalike = "Couldn't start the auto-off timer, so they're off again. Try again in a minute."
        with patch("device_control.views.call_service", return_value=(False, lookalike)):
            r = self.client.post(reverse("device_control_action"), data=body, content_type="application/json")
        self.assertEqual(r.status_code, 502)
        self.assertNotIn("on", r.json())
        self.broker.on("ha.call_service", lambda p: [False, lookalike])
        answer = self.call("set_heaters_fans", {"action": "on", "devices": "deck heaters"})
        self.assertEqual(answer, {"ok": False, "error": "Home Assistant couldn't switch the Deck Heaters."})

    def test_heaters_left_on_with_their_timer_unsaved_still_go_off_on_time(self):
        """#76 lead ruling: fail safe. A guest's on whose timer can't be saved,
        and whose off again fails too, keeps its deadline in memory: the
        worker turns the heaters off on time, and retries the save every tick
        until the store takes it."""
        import datetime as dt

        from device_control import worker
        self._set_minutes(45)
        self.broker.on("ha.call_service",
                       lambda p: [False, "boom"] if p["service"] == "turn_off" else [True, None])
        with patch("device_control.appliances._save", side_effect=RuntimeError("state store down")) as save:
            answer = self.call("set_heaters_fans", {"action": "on", "devices": "deck heaters"})
            self.assertFalse(answer["ok"])
            self.assertIn("please turn them off when you're done.", answer["error"])
            at = (self.now + dt.timedelta(minutes=45)).isoformat()
            self.assertEqual(self.pending(), {self.HEATERS: at})
            self.assertIsNone(self._stored_raw())
            for _ in range(2):  # not due: the save is retried every tick
                tries = save.call_count
                with self.assertLogs("device_control", "WARNING"):
                    self.assertEqual(worker.tick(), [])
                self.assertGreater(save.call_count, tries)
            self.broker.on("ha.call_service", lambda p: [True, None])
            self.now += dt.timedelta(minutes=45)
            self.broker.calls.clear()
            with self.assertLogs("device_control", "WARNING"):
                self.assertEqual(worker.tick(), [self.HEATERS])
            self.assertEqual(self.switched(), [("switch", "turn_off", self.HEATERS)])
            self.assertEqual(self.pending(), {})
        # The store back: the next write saves what memory holds.
        self._set_minutes(45)
        self.tile("on")
        self.assertEqual(self.pending(), {self.HEATERS: (self.now + dt.timedelta(minutes=45)).isoformat()})
        self.assertEqual(self._stored_raw(), {self.HEATERS: (self.now + dt.timedelta(minutes=45)).isoformat()})

    def _on_off_fails(self, on):
        """A send for switch_timed: the ON goes through, the OFF doesn't."""
        self.sent.append(on)
        return (True, None) if on else (False, "boom")

    def test_a_guest_on_with_its_deadlines_unread_still_gets_a_timer(self):
        """#76 review: a fresh process can't read the deadlines, HA takes the
        ON and refuses the OFF again. The heaters get a deadline in memory
        anyway (the setting's fallback), the worker writes it once the store
        answers, keeping the store's other deadlines, and turns them off on time."""
        import datetime as dt

        from bdh_sdk.storage import app_state
        from device_control import appliances, worker
        other = "switch.somewhere_else"
        later = (self.now + dt.timedelta(hours=5)).isoformat()
        app_state("device_control").set(appliances.AUTO_OFF_KEY, {other: later})
        appliances._reset()  # a fresh process
        self.sent = []
        with patch("device_control.appliances._stored", side_effect=RuntimeError("state store down")):
            ok, err, at = appliances.switch_timed(self.HEATERS, True, False, self._on_off_fails)
            self.assertFalse(ok)
            self.assertEqual(appliances.timer_code(err), appliances.NO_TIMER_STILL_ON)
            self.assertEqual(at, self.now + dt.timedelta(hours=2))
            self.assertEqual(err.at, at)
            self.assertEqual(self.sent, [True, False])
            with self.assertLogs("device_control", "WARNING"):
                self.assertEqual(worker.tick(), [])  # not due; can't write yet
        self.assertEqual(self._stored_raw(), {other: later})
        worker.tick()  # the store answers: written, merged
        self.assertEqual(self._stored_raw(), {other: later, self.HEATERS: at.isoformat()})
        self.now = at
        self.broker.calls.clear()
        self.assertEqual(worker.tick(), [self.HEATERS])
        self.assertEqual(self.switched(), [("switch", "turn_off", self.HEATERS)])
        self.assertEqual(self._stored_raw(), {other: later})

    def test_an_off_clears_an_unsaved_timer_for_good(self):
        """#76 review: heaters on with their timer unsaved, then a guest's
        OFF that HA takes while the store still fails. The deadline stays
        cleared: in memory now, and in the store once it answers; nothing
        turns them off later."""
        from device_control import appliances, worker
        self.sent = []
        with patch("device_control.appliances._save", side_effect=RuntimeError("state store down")):
            ok, err, at = appliances.switch_timed(self.HEATERS, True, False, self._on_off_fails)
            self.assertEqual(appliances.timer_code(err), appliances.NO_TIMER_STILL_ON)
            self.assertEqual(appliances.pending(), {self.HEATERS: at})
            with self.assertLogs("device_control", "WARNING"):
                self.assertEqual(appliances.switch_timed(self.HEATERS, False, False, lambda on: (True, None)),
                                 (True, None, None))
            self.assertEqual(appliances.pending(), {})
            with self.assertLogs("device_control", "WARNING"):
                worker.tick()
            self.assertEqual(appliances.pending(), {})
        worker.tick()
        self.assertEqual(appliances.pending(), {})
        self.assertFalse(self._stored_raw())
        self.now = at
        self.broker.calls.clear()
        self.assertEqual(worker.tick(), [])
        self.assertEqual(self.switched(), [])

    def test_a_due_off_reaches_ha_while_a_write_is_stuck(self):
        """#76 review: the worker turns a due deadline off first and writes
        after. A write stuck in the store (here another thread's retry)
        never holds up the OFF."""
        import threading
        import time

        from device_control import appliances, worker
        self.sent = []
        with patch("device_control.appliances._save", side_effect=RuntimeError("state store down")):
            _ok, _err, at = appliances.switch_timed(self.HEATERS, True, False, self._on_off_fails)
        self.assertEqual(appliances.pending(), {self.HEATERS: at})
        saving, release = threading.Event(), threading.Event()

        writing = threading.Event()

        def stuck(due):
            writing.set()
            saving.set()
            release.wait(60)  # stuck until the test releases it
            writing.clear()
            raise RuntimeError("state store down")
        self.addCleanup(release.set)
        off_sent, during = threading.Event(), []

        def ha(p):
            # Event-based, no wall-clock limit: the OFF must reach HA while
            # the write is still in progress (stuck until released below).
            during.append(writing.is_set())
            off_sent.set()
            return [True, None]
        self.broker.on("ha.call_service", ha)
        self.now = at
        ticked = []
        with patch("device_control.appliances._save", side_effect=stuck), \
                self.assertLogs("device_control", "WARNING"):
            writer = threading.Thread(target=appliances._flush_unwritten)
            writer.start()
            self.assertTrue(saving.wait(5))
            tick = threading.Thread(target=lambda: ticked.append(worker.tick()))
            tick.start()
            reached = off_sent.wait(5)  # released only after: a tick that waited on the write never gets here
            release.set()
            writer.join(5)
            tick.join(5)
        self.assertTrue(reached, "the due OFF waited on the write")
        self.assertEqual(during, [True])
        self.assertEqual(ticked, [[self.HEATERS]])

    def test_an_off_with_its_deadline_unread_cancels_the_stored_one(self):
        """#76 review: a fresh process can't read the deadlines; a guest's OFF
        that HA takes leaves a cancellation, so the store's old deadline is
        deleted once it answers and never turns off heaters switched on
        later. An admin's ON then isn't reported as exempt while that
        cancellation can't be written, and the guest's deadline it couldn't
        clear stays: once the store answers it's kept and enforced."""
        import datetime as dt

        from bdh_sdk.storage import app_state
        from device_control import appliances, worker
        start = self.now
        old = self.now + dt.timedelta(minutes=30)
        app_state("device_control").set(appliances.AUTO_OFF_KEY, {self.HEATERS: old.isoformat()})
        appliances._reset()  # a fresh process
        ok = lambda on: (True, None)  # noqa: E731
        with patch("device_control.appliances._stored", side_effect=RuntimeError("state store down")), \
                self.assertLogs("device_control", "WARNING"):
            self.assertEqual(appliances.switch_timed(self.HEATERS, False, False, ok), (True, None, None))
            self.assertEqual(worker.tick(), [])
        self.assertEqual(appliances.pending(), {})
        worker.tick()  # the store answers: the cancellation is written
        self.assertFalse(self._stored_raw())
        self.now = old + dt.timedelta(minutes=1)  # switched on elsewhere since
        self.broker.calls.clear()
        self.assertEqual(worker.tick(), [])
        self.assertEqual(self.switched(), [])
        # An admin's ON, same start.
        self.now = start
        app_state("device_control").set(appliances.AUTO_OFF_KEY, {self.HEATERS: old.isoformat()})
        appliances._reset()
        with patch("device_control.appliances._stored", side_effect=RuntimeError("state store down")), \
                self.assertLogs("device_control", "WARNING"):
            ok_, err, _at = appliances.switch_timed(self.HEATERS, True, True, ok)
            self.assertFalse(ok_)
            self.assertEqual(appliances.timer_code(err), appliances.OLD_TIMER_KEPT)
            worker.tick()  # the saver can't read the store yet
        self.assertEqual(worker.tick(), [])  # the store answers; not due
        self.assertEqual(self._stored_raw(), {self.HEATERS: old.isoformat()})
        self.assertEqual(appliances.pending(), {self.HEATERS: old})
        self.now = old
        self.broker.calls.clear()
        self.assertEqual(worker.tick(), [self.HEATERS])
        self.assertEqual(self.switched(), [("switch", "turn_off", self.HEATERS)])

    def _overlapping_cold_admin_ons(self, n):
        """A fresh process with a guest's deadline stored and every deadline
        read failing; ``n`` admin ONs overlap: each sends its command while
        the earlier ones are still on their reads, which end only once the
        last has sent. Every one is told the old timer may still apply; once
        the store answers, that deadline is still there and is enforced."""
        import datetime as dt
        import threading

        from bdh_sdk.storage import app_state
        from device_control import appliances, worker
        old = self.now + dt.timedelta(minutes=30)
        app_state("device_control").set(appliances.AUTO_OFF_KEY, {self.HEATERS: old.isoformat()})
        appliances._reset()  # a fresh process
        sent = [threading.Event() for _ in range(n)]
        self.addCleanup(sent[-1].set)
        reads = {}

        def stored(*args, **kwargs):
            name = threading.current_thread().name
            reads[name] = reads.get(name, 0) + 1
            if reads[name] == 3 and name != f"admin{n - 1}":
                sent[-1].wait(5)  # its last read, until the last ON has gone out
            raise RuntimeError("state store down")

        def send(i):
            def go(on):
                sent[i].set()
                return True, None
            return go
        results, threads = {}, []
        with patch("device_control.appliances._stored", side_effect=stored), \
                self.assertLogs("device_control", "WARNING"):
            for i in range(n):
                t = threading.Thread(name=f"admin{i}", target=lambda i=i: results.__setitem__(
                    i, appliances.switch_timed(self.HEATERS, True, True, send(i))))
                t.start()
                threads.append(t)
                self.assertTrue(sent[i].wait(5))
            for t in threads:
                t.join(10)
        for i in range(n):
            with self.subTest(request=i):
                ok, err, _at = results[i]
                self.assertFalse(ok)
                self.assertEqual(appliances.timer_code(err), appliances.OLD_TIMER_KEPT)
        self.assertEqual(worker.tick(), [])  # the store answers; not due
        self.assertEqual(self._stored_raw(), {self.HEATERS: old.isoformat()})
        self.assertEqual(appliances.pending(), {self.HEATERS: old})
        self.now = old
        self.broker.calls.clear()
        self.assertEqual(worker.tick(), [self.HEATERS])
        self.assertEqual(self.switched(), [("switch", "turn_off", self.HEATERS)])

    def test_two_overlapping_cold_admin_ons_leave_the_guest_timer(self):
        """#76 review: a failed admin clear leaves nothing the saver could
        apply, even when a second admin ON overlaps it."""
        self._overlapping_cold_admin_ons(2)

    def test_three_overlapping_cold_admin_ons_leave_the_guest_timer(self):
        self._overlapping_cold_admin_ons(3)

    def _heaters_on(self):
        self.states[self.HEATERS] = {"state": "on", "attributes": {}}

    def test_safety_net_after_a_late_admin_delete_and_a_restart(self):
        """#76 lead ruling (safety net): an admin's clear times out; a guest's
        newer ON saves its timer; the timed-out delete then lands and the app
        restarts before anything repairs the store. The heaters are still on
        and no deadline is left anywhere: the worker's safety net times them,
        and they go off within the setting plus a tick."""
        import datetime as dt

        from bdh_sdk.storage import app_state
        from device_control import appliances, worker
        ok = lambda on: (True, None)  # noqa: E731
        appliances.switch_timed(self.HEATERS, True, False, ok)
        flaky, _seen = self._save_times_out_once()
        with flaky, self.assertLogs("device_control", "WARNING"):
            self.assertEqual(appliances.switch_timed(self.HEATERS, True, True, ok), (True, None, None))
        self.now += dt.timedelta(minutes=5)
        _ok, _err, at = appliances.switch_timed(self.HEATERS, True, False, ok)
        self.assertEqual(self._stored_raw(), {self.HEATERS: at.isoformat()})
        self._heaters_on()
        app_state("device_control").delete(appliances.AUTO_OFF_KEY)  # the late delete
        appliances._reset()  # a restart before any repair
        with self.assertLogs("device_control", "WARNING"):
            self.assertEqual(worker.tick(), [])  # seen on: timed now
        net = self.now + dt.timedelta(hours=2)
        self.assertEqual(appliances.pending(), {self.HEATERS: net})
        self.assertEqual(self._stored_raw(), {self.HEATERS: net.isoformat()})  # saved, best effort
        self.now = net - dt.timedelta(seconds=30)
        self.assertEqual(worker.tick(), [])
        self.now = net
        self.broker.calls.clear()
        self.assertEqual(worker.tick(), [self.HEATERS])
        self.assertEqual(self.switched(), [("switch", "turn_off", self.HEATERS)])
        self.assertEqual(worker.tick(), [])  # off now: nothing more
        self.assertEqual(appliances.pending(), {})

    def test_safety_net_with_the_store_down_at_startup(self):
        """#76 lead ruling (safety net): the app starts with the heaters on and
        the state store down. Nothing is known of their deadline; the worker
        times them anyway (in memory) and turns them off on time, the store
        still down."""
        import datetime as dt

        from device_control import appliances, worker
        self._heaters_on()
        appliances._reset()  # a fresh process
        with patch("device_control.appliances._stored", side_effect=RuntimeError("state store down")), \
                patch("device_control.appliances._save", side_effect=RuntimeError("state store down")), \
                self.assertLogs("device_control", "WARNING"):
            self.assertEqual(worker.tick(), [])
            self.now += dt.timedelta(minutes=119)
            self.assertEqual(worker.tick(), [])
            self.now += dt.timedelta(minutes=1)
            self.broker.calls.clear()
            self.assertEqual(worker.tick(), [self.HEATERS])
            self.assertEqual(self.switched(), [("switch", "turn_off", self.HEATERS)])
            self.assertEqual(worker.tick(), [])

    def test_safety_net_with_every_store_down_from_cold_uses_the_default(self):
        """#76 lead ruling: the guarantee holds with the stores down. A fresh
        process that has never read the setting (the settings store down)
        and can't read or write the deadlines times heaters that are on with
        the default 120 minutes, and turns them off then."""
        import datetime as dt

        from bdh_sdk import settings as sdk_settings
        from bdh_sdk.testing import FakeBroker
        from device_control import appliances, worker

        def down(p):
            raise FakeBroker.Error("unavailable", "hub restarting", status=503)
        self._set_minutes(45)  # what the store would say, if it answered
        self._heaters_on()
        appliances._reset()  # a fresh process
        self.broker.on("settings.get", down)
        sdk_settings._store.clear()
        with patch("device_control.appliances._stored", side_effect=RuntimeError("state store down")), \
                patch("device_control.appliances._save", side_effect=RuntimeError("state store down")), \
                self.assertLogs("device_control", "WARNING"):
            self.assertEqual(worker.tick(), [])
            self.now += dt.timedelta(minutes=119)
            self.assertEqual(worker.tick(), [])
            self.now += dt.timedelta(minutes=1)
            self.broker.calls.clear()
            self.assertEqual(worker.tick(), [self.HEATERS])
            self.assertEqual(self.switched(), [("switch", "turn_off", self.HEATERS)])

    def test_safety_net_uses_the_last_setting_read_while_the_store_is_down(self):
        """#76 lead ruling: the settings store goes down after answering 45; the
        net times heaters that are on with 45, not the default."""
        import datetime as dt

        from bdh_sdk.testing import FakeBroker
        from device_control import appliances, worker
        self._set_minutes(45)
        appliances._reset()
        self.assertEqual(worker.tick(), [])  # reads 45; nothing on yet

        def down(p):
            raise FakeBroker.Error("unavailable", "hub restarting", status=503)
        self.broker.on("settings.get", down)
        self._heaters_on()
        with self.assertLogs("device_control", "WARNING"):
            self.assertEqual(worker.tick(), [])
        self.assertEqual(appliances._known[1], {self.HEATERS: self.now + dt.timedelta(minutes=45)})

    def _off_missed(self):
        """HA answers OFF with success but the heaters stay on (a relay missed it)."""
        def ha(p):
            if p["service"] == "turn_on":
                self.states[p["entity_id"]] = {"state": "on", "attributes": {}}
            return [True, None]
        self.broker.on("ha.call_service", ha)

    def test_a_due_off_that_ha_acks_but_misses_is_resent_never_retimed(self):
        """#76 review: HA takes the due OFF (success) but the heaters still
        read on. The original deadline stays, in memory and the store, and
        the OFF goes again the next tick; the safety net never gives them a
        fresh countdown. A read that's missing after the OFF does the same.
        Once HA reads off, the deadline is cleared."""
        import datetime as dt

        from device_control import appliances, worker
        ok = lambda on: (True, None)  # noqa: E731
        self._heaters_on()
        _ok, _err, at = appliances.switch_timed(self.HEATERS, True, False, ok)
        self._off_missed()
        self.now = at
        self.broker.calls.clear()
        self.assertEqual(worker.tick(), [self.HEATERS])
        self.assertEqual(self.switched(), [("switch", "turn_off", self.HEATERS)])
        self.assertEqual(self.states[self.HEATERS]["state"], "on")
        self.assertEqual(appliances.pending(), {self.HEATERS: at})  # not now + 2 h
        self.assertEqual(self._stored_raw(), {self.HEATERS: at.isoformat()})
        # The next read is missing (HA reports nothing): still owed, resent.
        self.broker.on("ha.get_entity_states", lambda p: {})
        self.now += dt.timedelta(seconds=30)
        self.broker.calls.clear()
        self.assertEqual(worker.tick(), [self.HEATERS])
        self.assertEqual(self.switched(), [("switch", "turn_off", self.HEATERS)])
        self.assertEqual(appliances.pending(), {self.HEATERS: at})
        # HA takes it and reads off: done.
        self.broker.on("ha.get_entity_states",
                       lambda p: {eid: dict(self.states[eid], entity_id=eid)
                                  for eid in p["entity_ids"] if eid in self.states})
        self.states[self.HEATERS] = {"state": "off", "attributes": {}}
        self.now += dt.timedelta(seconds=30)
        self.assertEqual(worker.tick(), [self.HEATERS])
        self.assertEqual(appliances.pending(), {})
        self.assertFalse(self._stored_raw())
        self.broker.calls.clear()
        self.assertEqual(worker.tick(), [])
        self.assertEqual(self.switched(), [])

    def test_a_shorter_setting_brings_a_running_timer_in(self):
        """#76 review: a guest's 120-minute timer is running and the setting
        drops to 15. The next tick brings it in to now + 15, once (it doesn't
        creep), and the heaters go off then."""
        import datetime as dt

        from device_control import appliances, worker
        ok = lambda on: (True, None)  # noqa: E731
        self._heaters_on()
        _ok, _err, at = appliances.switch_timed(self.HEATERS, True, False, ok)
        self.assertEqual(at, self.now + dt.timedelta(hours=2))
        self._set_minutes(15)
        limit = self.now + dt.timedelta(minutes=15)
        with self.assertLogs("device_control", "WARNING"):
            self.assertEqual(worker.tick(), [])
        self.assertEqual(appliances.pending(), {self.HEATERS: limit})
        self.assertEqual(self._stored_raw(), {self.HEATERS: limit.isoformat()})
        self.now += dt.timedelta(minutes=5)
        self.assertEqual(worker.tick(), [])
        self.assertEqual(appliances.pending(), {self.HEATERS: limit})  # not moved on
        self.now = limit
        self.assertEqual(worker.tick(), [self.HEATERS])

    def test_a_shorter_setting_bounds_a_stored_timer_after_a_restart(self):
        """#76 review: a 120-minute timer is saved, the setting is changed to
        15 and the app restarts with the heaters on, the settings store down
        at first (the net's default, 120, bounds nothing). The first tick
        that reads 15 brings the stored timer in to now + 15."""
        import datetime as dt

        from bdh_sdk import settings as sdk_settings
        from bdh_sdk.testing import FakeBroker
        from device_control import appliances, worker
        ok = lambda on: (True, None)  # noqa: E731
        self._heaters_on()
        _ok, _err, at = appliances.switch_timed(self.HEATERS, True, False, ok)
        self._set_minutes(15)
        appliances._reset()  # a restart

        def down(p):
            raise FakeBroker.Error("unavailable", "hub restarting", status=503)
        self.broker.on("settings.get", down)
        sdk_settings._store.clear()
        self.now += dt.timedelta(minutes=1)
        with self.assertLogs("device_control", "WARNING"):
            self.assertEqual(worker.tick(), [])
        self.assertEqual(appliances.pending(), {self.HEATERS: at})
        self.broker.handlers.pop("settings.get")
        with self.assertLogs("device_control", "WARNING"):
            self.assertEqual(worker.tick(), [])
        limit = self.now + dt.timedelta(minutes=15)
        self.assertEqual(appliances.pending(), {self.HEATERS: limit})
        self.now = limit
        self.assertEqual(worker.tick(), [self.HEATERS])

    def test_a_stuck_ha_read_never_holds_up_the_worker(self):
        """#76 review: the worker's read of HA's states (after the due OFFs) is
        stuck. The due OFF has gone out, the tick returns without it, and the
        next tick sends the OFF again (unconfirmed) without starting another
        read. Event-based: the read stays stuck until the test ends."""
        import threading

        from device_control import appliances, worker
        ok = lambda on: (True, None)  # noqa: E731
        self._heaters_on()
        _ok, _err, at = appliances.switch_timed(self.HEATERS, True, False, ok)
        release, reads = threading.Event(), []
        self.addCleanup(release.set)

        def stuck(p):
            reads.append(1)
            release.wait(30)
            return {}
        self.broker.on("ha.get_entity_states", stuck)
        self._off_missed()
        self.now = at
        out = []
        with patch("device_control.appliances.HA_READ_SECONDS", 0.2, create=True), self.assertLogs("device_control", "WARNING"):
            for _ in range(2):
                self.broker.calls.clear()
                t = threading.Thread(target=lambda: out.append(worker.tick()), daemon=True)
                t.start()
                t.join(5)
                self.assertFalse(t.is_alive(), "the tick waited on HA's read")
                self.assertFalse(release.is_set())
                self.assertEqual(self.switched(), [("switch", "turn_off", self.HEATERS)])
        self.assertEqual(out, [[self.HEATERS], [self.HEATERS]])
        self.assertEqual(len(reads), 1)
        self.assertEqual(appliances.pending(), {self.HEATERS: at})

    def test_slow_ha_reads_still_time_heaters_on_after_a_restart(self):
        """#76 review 8262614502: every read of HA's states takes longer than
        the tick waits. The app has just restarted with the heaters on and no
        deadline. Each read's result is used the next tick, so the heaters
        get a deadline (from the tick that started the read), go off when it's
        due, and the deadline clears once a late read sees them off.
        Event-based: each read finishes only when the test lets it, after its
        tick has stopped waiting."""
        import datetime as dt
        import threading

        from device_control import appliances, worker
        gate = threading.Event()
        self.addCleanup(gate.set)
        fast = self.broker.handlers["ha.get_entity_states"]

        def slow(p):
            gate.wait(10)
            return fast(p)
        self.broker.on("ha.get_entity_states", slow)
        self._heaters_on()
        appliances._reset()  # a restart: no deadline anywhere

        def tick_then_finish_the_read():
            before = set(threading.enumerate())  # another test's read may still be ending
            with patch("device_control.appliances.HA_READ_SECONDS", 0.05):
                out = worker.tick()
            running = [t for t in threading.enumerate()
                       if t.name == "device-control-ha-read" and t.is_alive() and t not in before]
            self.assertEqual(len(running), 1, "the tick didn't leave one read running")
            gate.set()
            running[0].join(5)
            self.assertFalse(running[0].is_alive())
            gate.clear()
            return out

        start = self.now
        with self.assertLogs("device_control", "WARNING"):
            self.assertEqual(tick_then_finish_the_read(), [])
        self.assertEqual(appliances.pending(), {})
        self.now += dt.timedelta(seconds=30)
        with self.assertLogs("device_control", "WARNING"):
            self.assertEqual(tick_then_finish_the_read(), [])
        self.assertEqual(appliances.pending(), {self.HEATERS: start + dt.timedelta(hours=2)})
        self.now = start + dt.timedelta(hours=2)
        self.broker.calls.clear()
        with self.assertLogs("device_control", "WARNING"):
            self.assertEqual(tick_then_finish_the_read(), [self.HEATERS])
        self.assertEqual(self.switched(), [("switch", "turn_off", self.HEATERS)])
        self.assertEqual(self.states[self.HEATERS]["state"], "off")
        self.now += dt.timedelta(seconds=30)
        self.broker.calls.clear()
        with self.assertLogs("device_control", "WARNING"):
            self.assertEqual(tick_then_finish_the_read(), [])
        self.assertEqual(self.switched(), [])
        self.assertEqual(appliances.pending(), {})

    def test_worker_ticks_start_every_tick_however_long_one_takes(self):
        """#76 review: a slow tick (here 25 s of reads) doesn't push the next
        one back: the loop waits the rest of TICK, never TICK after it."""
        from device_control import worker
        clock, waits = [1000.0], []

        class Stop(Exception):
            pass

        class Wake:
            def clear(self):
                pass

            def wait(self, seconds):
                waits.append(seconds)
                clock[0] += seconds
                if len(waits) == 4:
                    raise Stop

        def slow_tick():
            clock[0] += [25, 40, 0][len(waits) - 1]
        with patch("device_control.worker._wake", Wake()), \
                patch("device_control.worker.monotonic", side_effect=lambda: clock[0], create=True), \
                patch("device_control.worker.tick", side_effect=slow_tick), \
                self.assertRaises(Stop):
            worker._loop()
        self.assertEqual(waits, [worker.FIRST_DELAY, 5, 0, worker.TICK])

    def test_an_admins_exemption_survives_an_unavailable_reading(self):
        """#76 review: an admin's ON, then HA reads the heaters unavailable or
        unknown (neither went off) and on again: still exempt, no timer.
        Only a reading of off ends the exemption."""
        from device_control import appliances, worker
        self.assertEqual(self.call("set_heaters_fans", {"action": "on", "devices": "deck heaters"}, mode="admin"),
                         {"ok": True, "result": "The Deck Heaters are on."})
        for blip in ("unavailable", "unknown"):
            self.states[self.HEATERS] = {"state": blip, "attributes": {}}
            self.assertEqual(worker.tick(), [])
            self._heaters_on()
            self.assertEqual(worker.tick(), [])
            self.assertEqual(appliances.pending(), {})

    def test_an_admins_exemption_lasts_until_a_restart(self):
        """#76 lead ruling (safety net): an admin's untimed ON is exempt for the
        life of the process. After a restart the heaters fall under the
        safety net and go off the setting later. Switched off and on by a
        guest meanwhile, the exemption is gone."""
        import datetime as dt

        from device_control import appliances, worker
        self.assertEqual(self.call("set_heaters_fans", {"action": "on", "devices": "deck heaters"}, mode="admin"),
                         {"ok": True, "result": "The Deck Heaters are on."})
        self.assertEqual(self.states[self.HEATERS]["state"], "on")
        for _ in range(2):
            self.assertEqual(worker.tick(), [])
            self.assertEqual(appliances.pending(), {})
            self.now += dt.timedelta(hours=3)
        appliances._reset()  # a restart
        with self.assertLogs("device_control", "WARNING"):
            self.assertEqual(worker.tick(), [])
        self.assertEqual(appliances.pending(), {self.HEATERS: self.now + dt.timedelta(hours=2)})
        self.now += dt.timedelta(hours=2)
        self.broker.calls.clear()
        self.assertEqual(worker.tick(), [self.HEATERS])
        self.assertEqual(self.switched(), [("switch", "turn_off", self.HEATERS)])
        # Exempt again, then seen off (switched at the wall): the exemption ends.
        self.call("set_heaters_fans", {"action": "on", "devices": "deck heaters"}, mode="admin")
        self.assertEqual(worker.tick(), [])
        self.states[self.HEATERS] = {"state": "off", "attributes": {}}
        self.assertEqual(worker.tick(), [])
        self._heaters_on()  # on again at the wall
        with self.assertLogs("device_control", "WARNING"):
            self.assertEqual(worker.tick(), [])
        self.assertEqual(appliances.pending(), {self.HEATERS: self.now + dt.timedelta(hours=2)})

    def test_safety_net_never_fires_with_the_auto_off_at_0(self):
        """#76 lead ruling (safety net): with the setting at 0 heaters that are
        on are left alone, however long; nor when the setting can't be read
        fresh. Back on (45 min), the worker times them and turns them off."""
        import datetime as dt

        from bdh_sdk.testing import FakeBroker
        from device_control import appliances, worker
        self._heaters_on()
        appliances._reset()
        self._set_minutes(0)
        for _ in range(3):
            self.assertEqual(worker.tick(), [])
            self.assertEqual(appliances.pending(), {})
            self.now += dt.timedelta(hours=3)
        self.assertEqual(self.switched(), [])

        def down(p):
            raise FakeBroker.Error("unavailable", "hub restarting", status=503)
        self.broker.on("settings.get", down)
        self._stale_zero()
        with self.assertLogs("device_control", "WARNING"):
            self.assertEqual(worker.tick(), [])
        self.assertEqual(self._stored_raw(), None)
        self.broker.handlers.pop("settings.get")
        self._set_minutes(45)
        with self.assertLogs("device_control", "WARNING"):
            self.assertEqual(worker.tick(), [])
        self.assertEqual(appliances.pending(), {self.HEATERS: self.now + dt.timedelta(minutes=45)})
        self.now += dt.timedelta(minutes=45)
        self.assertEqual(worker.tick(), [self.HEATERS])
        self.assertEqual(self.switched(), [("switch", "turn_off", self.HEATERS)])

    def test_a_stuck_save_never_holds_up_the_next_due_off(self):
        """#76 review: a deadline in memory only, its save stuck in the store
        across the deadline. A tick just before it doesn't wait on the save,
        and the next one turns the heaters off on time; the saver runs apart."""
        import datetime as dt
        import threading
        import time

        from device_control import appliances, worker
        self.sent = []
        with patch("device_control.appliances._save", side_effect=RuntimeError("state store down")):
            _ok, _err, at = appliances.switch_timed(self.HEATERS, True, False, self._on_off_fails)
        self.assertEqual(appliances.pending(), {self.HEATERS: at})
        saving, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def stuck(due):
            saving.set()
            release.wait(5)
            raise RuntimeError("state store down")
        self.broker.on("ha.call_service", lambda p: [True, None])
        self.now = at - dt.timedelta(seconds=10)
        with patch("device_control.appliances._save", side_effect=stuck), \
                self.assertLogs("device_control", "WARNING"):
            start = time.monotonic()
            self.assertEqual(worker.tick(), [])
            took = time.monotonic() - start
            self.assertTrue(saving.is_set())
            self.assertLess(took, 2, "the tick waited on the save")
            self.now = at + dt.timedelta(seconds=20)
            self.broker.calls.clear()
            start = time.monotonic()
            self.assertEqual(worker.tick(), [self.HEATERS])
            self.assertLess(time.monotonic() - start, 2)
            self.assertEqual(self.switched(), [("switch", "turn_off", self.HEATERS)])
            release.set()
            worker.tick()
        self.assertEqual(appliances.pending(), {})

    def _save_times_out_once(self):
        """``_save`` whose first write raises (a timeout: it may land later)."""
        from device_control import appliances
        real, seen = appliances._save, []

        def save(due):
            seen.append(dict(due))
            if len(seen) == 1:
                raise RuntimeError("timed out")
            return real(due)
        return patch("device_control.appliances._save", side_effect=save), seen

    def test_a_late_delete_never_erases_a_newer_timer(self):
        """#76 review: an OFF's delete times out and its retry saves; a newer
        guest ON saves its deadline; then the timed-out delete lands. The
        countdown stays (memory is never read over), the store is rewritten,
        and the heaters go off on time."""
        import datetime as dt

        from bdh_sdk.storage import app_state
        from device_control import appliances, worker
        ok = lambda on: (True, None)  # noqa: E731
        appliances.switch_timed(self.HEATERS, True, False, ok)
        flaky, _seen = self._save_times_out_once()
        with flaky, self.assertLogs("device_control", "WARNING"):
            self.assertEqual(appliances.switch_timed(self.HEATERS, False, False, ok), (True, None, None))
        self.now += dt.timedelta(minutes=10)
        _ok, _err, at = appliances.switch_timed(self.HEATERS, True, False, ok)
        self.assertEqual(self._stored_raw(), {self.HEATERS: at.isoformat()})
        app_state("device_control").delete(appliances.AUTO_OFF_KEY)  # the late delete
        self.assertEqual(appliances.pending(), {self.HEATERS: at})
        with self.assertLogs("device_control", "WARNING"):
            self.assertEqual(worker.tick(), [])  # not due; the store is put right
        self.assertEqual(self._stored_raw(), {self.HEATERS: at.isoformat()})
        self.now = at
        self.broker.calls.clear()
        self.assertEqual(worker.tick(), [self.HEATERS])
        self.assertEqual(self.switched(), [("switch", "turn_off", self.HEATERS)])

    def test_a_late_write_never_brings_back_an_older_timer(self):
        """#76 review: a guest ON's first write times out and its retry saves;
        an hour later a new ON saves a later deadline; then the first write
        lands. The old deadline never turns the heaters off early."""
        import datetime as dt

        from bdh_sdk.storage import app_state
        from device_control import appliances, worker
        ok = lambda on: (True, None)  # noqa: E731
        flaky, seen = self._save_times_out_once()
        with flaky, self.assertLogs("device_control", "WARNING"):
            _ok, _err, first = appliances.switch_timed(self.HEATERS, True, False, ok)
        self.now += dt.timedelta(hours=1)
        _ok, _err, at = appliances.switch_timed(self.HEATERS, True, False, ok)
        self.assertEqual(self._stored_raw(), {self.HEATERS: at.isoformat()})
        app_state("device_control").set(appliances.AUTO_OFF_KEY,  # the late write
                                        {eid: when.isoformat() for eid, when in seen[0].items()})
        self.now = first + dt.timedelta(minutes=1)
        self.broker.calls.clear()
        with self.assertLogs("device_control", "WARNING"):
            self.assertEqual(worker.tick(), [])
        self.assertEqual(self.switched(), [])
        self.assertEqual(appliances.pending(), {self.HEATERS: at})
        self.assertEqual(self._stored_raw(), {self.HEATERS: at.isoformat()})

    def test_an_on_that_may_have_reached_ha_is_timed_anyway(self):
        """#76 review: a guest's ON that times out (or fails) may still have
        reached HA: the heaters get a deadline anyway, written by the saver,
        and the worker turns them off on time. An admin's failed ON adds none."""
        import datetime as dt

        from device_control import appliances, worker
        from device_control.ha_client import HAError

        def timeout(on):
            raise HAError("timed out")
        with self.assertRaises(HAError):
            appliances.switch_timed(self.HEATERS, True, False, timeout)
        at = self.now + dt.timedelta(hours=2)
        self.assertEqual(appliances.pending(), {self.HEATERS: at})
        worker.tick()
        self.assertEqual(self._stored_raw(), {self.HEATERS: at.isoformat()})
        self.now += dt.timedelta(minutes=10)
        with self.assertLogs("device_control", "WARNING"):
            self.assertEqual(appliances.switch_timed(self.HEATERS, True, False, lambda on: (False, "timed out")),
                             (False, "timed out", None))
        at = self.now + dt.timedelta(hours=2)
        self.assertEqual(appliances.pending(), {self.HEATERS: at})
        self.assertEqual(appliances.switch_timed(self.HEATERS, True, True, lambda on: (False, "boom")),
                         (False, "boom", None))
        self.assertEqual(appliances.pending(), {self.HEATERS: at})  # the admin's failed ON changes nothing
        self.now = at
        self.broker.calls.clear()
        self.assertEqual(worker.tick(), [self.HEATERS])
        self.assertEqual(self.switched(), [("switch", "turn_off", self.HEATERS)])

    def _hold_after_flush(self, thread_name):
        """Hold ``thread_name``'s switch_timed between its failed write and
        its failure handling, until released."""
        import threading

        from device_control import appliances
        real = appliances._merged  # switch_timed's first step once its write failed
        held, go = threading.Event(), threading.Event()

        def merged(changes):
            if threading.current_thread().name == thread_name and not held.is_set():
                held.set()
                go.wait(5)
            return real(changes)
        p = patch("device_control.appliances._merged", side_effect=merged)
        p.start()
        self.addCleanup(p.stop)
        return held, go

    def test_a_stale_failure_never_undoes_a_newer_on(self):
        """#76 review: request A's ON (its deadlines unread) fails to save;
        before A handles that, request B sends a newer ON. A doesn't send its
        undo OFF over B's ON."""
        import datetime as dt
        import threading

        from device_control import appliances
        real_stored, real_save = appliances._stored, appliances._save
        b_saving, b_release = threading.Event(), threading.Event()

        def stored(*a, **k):
            if threading.current_thread().name == "A":
                raise RuntimeError("state store down")
            return real_stored(*a, **k)

        def save(due):
            name = threading.current_thread().name
            if name == "A":
                raise RuntimeError("state store down")
            if name == "B":
                b_saving.set()
                b_release.wait(5)
            return real_save(due)
        sent, results = [], {}

        def send(who):
            def go(on):
                sent.append((who, on))
                return True, None
            return go
        held, go = self._hold_after_flush("A")
        with patch("device_control.appliances._stored", side_effect=stored), \
                patch("device_control.appliances._save", side_effect=save), \
                self.assertLogs("device_control", "WARNING"):
            a = threading.Thread(name="A", target=lambda: results.update(
                A=appliances.switch_timed(self.HEATERS, True, False, send("A"))))
            a.start()
            self.assertTrue(held.wait(5))
            self.now += dt.timedelta(minutes=1)
            b = threading.Thread(name="B", target=lambda: results.update(
                B=appliances.switch_timed(self.HEATERS, True, False, send("B"))))
            b.start()
            self.assertTrue(b_saving.wait(5))
            go.set()
            a.join(5)
            b_release.set()
            b.join(5)
        self.assertEqual(sent, [("A", True), ("B", True)])
        b_at = self.now + dt.timedelta(hours=2)
        self.assertEqual(results["B"], (True, None, b_at))
        self.assertEqual(appliances.pending(), {self.HEATERS: b_at})

    def test_a_failure_saved_meanwhile_isnt_undone(self):
        """#76 review: request A's write fails, and before A handles that the
        worker's retry saves it. A reports its ON done and sends no undo."""
        import datetime as dt
        import threading

        from device_control import appliances
        real_save = appliances._save

        def save(due):
            if threading.current_thread().name == "A":
                raise RuntimeError("state store down")
            return real_save(due)
        sent, results = [], {}

        def send(on):
            sent.append(on)
            return True, None
        held, go = self._hold_after_flush("A")
        with patch("device_control.appliances._save", side_effect=save), \
                self.assertLogs("device_control", "WARNING"):
            a = threading.Thread(name="A", target=lambda: results.update(
                A=appliances.switch_timed(self.HEATERS, True, False, send)))
            a.start()
            self.assertTrue(held.wait(5))
            appliances._flush_unwritten()  # the worker's retry, in this thread: saved
            go.set()
            a.join(5)
        at = self.now + dt.timedelta(hours=2)
        self.assertEqual(results["A"], (True, None, at))
        self.assertEqual(sent, [True])
        self.assertEqual(self._stored_raw(), {self.HEATERS: at.isoformat()})

    def test_admin_on_that_cant_clear_a_guest_timer_says_so(self):
        """#76 review: an admin's on is only reported untimed once the guest's
        deadline is gone. If it can't be cleared, the tile and voice say the
        old timer may still turn them off, and the deadline is still there."""
        from django.contrib.auth import get_user_model

        from device_control import appliances
        self.tile("on")
        before = self.pending()
        self.assertEqual(list(before), [self.HEATERS])
        self.client.force_login(get_user_model().objects.create_user("tile_admin", password="x", is_staff=True))
        body = json.dumps({"entity_id": self.HEATERS, "action": "on", "type": "switch"})
        with patch("device_control.appliances._save", side_effect=RuntimeError("state store down")) as save, \
                patch("device_control.views.call_service", return_value=(True, None)) as call:
            r = self.client.post(reverse("device_control_action"), data=body, content_type="application/json")
            self.assertEqual(save.call_count, 2)  # retried
        self.client.logout()
        self.assertEqual(r.status_code, 500)
        self.assertEqual(r.json(), {"ok": False, "on": True, "error": "They're on, but an earlier auto-off timer "
                                    "couldn't be cleared, so they may still turn off on it. Try again in a minute."})
        self.assertEqual([c.args[:3] for c in call.call_args_list], [("switch", "turn_on", self.HEATERS)])
        self.assertEqual(self.pending(), before)
        with patch("device_control.appliances._save", side_effect=RuntimeError("state store down")):
            answer = self.call("set_heaters_fans", {"action": "on", "devices": "deck heaters"}, mode="admin")
        self.assertEqual(answer, {"ok": False, "error": "The Deck Heaters are on, but an earlier auto-off timer "
                                                        "couldn't be cleared, so they may still turn off on it."})
        # The store back: cleared, and said plainly.
        self.assertEqual(self.call("set_heaters_fans", {"action": "on", "devices": "deck heaters"}, mode="admin"),
                         {"ok": True, "result": "The Deck Heaters are on."})
        self.assertEqual(self.pending(), {})

    def test_a_fan_that_fails_after_the_heaters_keeps_the_turn_them_off_warning(self):
        """#76 review: heaters on with no timer (the save and the off again
        failed), then the fan's call raises (the hub or HA went away). The
        guest is still told to turn the heaters off. Nothing known (the first
        call raises) still gets the generic answer."""
        from bdh_sdk.testing import FakeBroker
        from device_control import appliances, assistant
        fan = appliances.resolve("powder room exhaust fan")[0]["entity_id"]

        def call_service(p):
            if p["entity_id"] == fan:
                raise FakeBroker.Error("unavailable", "hub restarting", status=503)
            return [False, "boom"] if p["service"] == "turn_off" else [True, None]
        self.broker.on("ha.call_service", call_service)
        with patch("device_control.appliances._save", side_effect=RuntimeError("state store down")):
            answer = self.call("set_heaters_fans", {"action": "on",
                                                    "devices": "deck heaters and powder room exhaust fan"})
        self.assertEqual(answer, {"ok": False, "error": (
            "The Powder Room Exhaust Fan didn't respond. The Deck Heaters are on and should turn off on "
            "their own at 9:40 PM, but I couldn't save the auto-off timer. To be sure, please turn them "
            "off when you're done.")})
        self.assertEqual(self.switched()[:2], [("switch", "turn_on", self.HEATERS),
                                               ("switch", "turn_off", self.HEATERS)])
        self.assertEqual(self.call("set_heaters_fans", {"action": "on", "devices": "powder room exhaust fan"}),
                         {"ok": False, "error": assistant.HEATERS_FANS_DOWN})

    def _set_minutes(self, minutes):
        from bdh_sdk import settings as sdk_settings
        self.broker.settings[("device_control", "heater_auto_off_minutes")] = minutes
        sdk_settings._store.clear()  # the SDK caches settings for 5 s

    def _stale_zero(self):
        """A poll that read 0 answers late: 0 in the SDK's settings cache."""
        import time

        from bdh_sdk import settings as sdk_settings
        sdk_settings._store._cache[("device_control", "heater_auto_off_minutes")] = (time.monotonic(), (True, 0))

    def clock(self, minutes):
        from device_control import appliances
        import datetime as dt
        return appliances.clock(self.now + dt.timedelta(minutes=minutes))

    def _stored_raw(self):
        from bdh_sdk.storage import app_state
        from device_control import appliances
        return app_state("device_control").get(appliances.AUTO_OFF_KEY)

    def test_polls_at_setting_0_show_no_time_and_write_nothing(self):
        """#76 review: with the setting at 0 the polls (Deck tab, voice's
        status) show no countdown and never write: only locked paths clear
        deadlines, so a poll can't wipe one a guest's on saves meanwhile."""
        self.tile("on")
        self.states[self.HEATERS] = {"state": "on", "attributes": {}}
        saved = self._stored_raw()
        self.assertTrue(saved)
        self._set_minutes(0)
        self.assertNotIn("off_at", self.tile_states()[self.HEATERS])
        self.assertEqual(self.call("list_heaters_fans", {"devices": "deck heaters"})["result"],
                         "Deck Heaters: on.")
        self.assertEqual(self._stored_raw(), saved)

    def test_worker_at_setting_0_turns_nothing_off_and_clears_the_deadlines(self):
        """#76 review: the worker alone (no poll first): a due deadline from
        before the setting went to 0 doesn't fire, and is cleared under the
        lock. A failed clear isn't counted: it's retried next tick."""
        import datetime as dt

        from bdh_sdk.storage import app_state as real_state
        from device_control import worker
        self.tile("on")
        self.now += dt.timedelta(hours=3)  # long due
        self._set_minutes(0)
        self.broker.calls.clear()

        class Flaky:
            def __init__(self, app):
                self.real = real_state(app)

            def get(self, key, **kw):
                return self.real.get(key, **kw)

            def delete(self, key):
                raise RuntimeError("state store down")

        with patch("device_control.appliances.app_state", Flaky), self.assertLogs("device_control", "WARNING"):
            self.assertEqual(worker.tick(), [])
        self.assertTrue(self._stored_raw())  # still there; cleared in memory, the next tick writes it
        self.assertEqual(worker.tick(), [])
        self.assertIsNone(self._stored_raw())
        self.assertEqual(self.switched(), [])
        # Back on: nothing old comes back; a new on is timed again.
        self._set_minutes(45)
        self.assertEqual(self.pending(), {})
        self.assertEqual(self.tile("on").get("off_at"), "11:25 PM")  # 10:40 PM + 45 min

    def test_a_stale_zero_in_the_settings_cache_doesnt_clear_a_new_timer(self):
        """#76 review: the timer was off (0) and is back on; a guest's on saved
        a new deadline. A poll that read 0 before then answers last and puts
        0 in the SDK's settings cache. The worker asks the store itself before
        clearing: the new deadline stays, and turns the heaters off when due."""
        import datetime as dt

        from device_control import worker
        self._set_minutes(0)
        self._set_minutes(45)
        self.assertEqual(self.tile("on").get("off_at"), "8:25 PM")
        saved = self._stored_raw()
        self._stale_zero()
        self.assertEqual(worker.tick(), [])
        self.assertEqual(self._stored_raw(), saved)
        self.now += dt.timedelta(minutes=46)
        self.broker.calls.clear()
        self._stale_zero()
        self.assertEqual(worker.tick(), [self.HEATERS])
        self.assertEqual(self.switched(), [("switch", "turn_off", self.HEATERS)])
        self.assertIsNone(self._stored_raw())

    def test_a_settings_outage_past_the_deadline_still_turns_them_off_on_time(self):
        """#76 lead ruling: fail safe. The settings store stops answering (the
        cache holds a stale 0, or nothing) and stays down past the deadline:
        the deadline is kept, and at the deadline the heaters go off. Only the
        store's own 0 clears deadlines without turning anything off."""
        import datetime as dt

        from bdh_sdk import settings as sdk_settings
        from bdh_sdk.testing import FakeBroker
        from device_control import worker

        def down(p):
            raise FakeBroker.Error("unavailable", "hub restarting", status=503)
        for stale in (True, False):
            with self.subTest(stale_zero=stale):
                self.broker.handlers.pop("settings.get", None)
                self._set_minutes(45)
                self.assertEqual(self.tile("on").get("off_at"), self.clock(45))
                saved = self._stored_raw()
                self.broker.on("settings.get", down)
                if stale:
                    self._stale_zero()
                else:
                    sdk_settings._store.clear()
                with self.assertLogs("device_control", "WARNING"):
                    self.assertEqual(worker.tick(), [])   # not due yet: kept
                self.assertEqual(self._stored_raw(), saved)
                self.now += dt.timedelta(minutes=45)       # due, the store still down
                self.broker.calls.clear()
                with self.assertLogs("device_control", "WARNING"):
                    self.assertEqual(worker.tick(), [self.HEATERS])
                self.assertEqual(self.switched(), [("switch", "turn_off", self.HEATERS)])
                self.assertIsNone(self._stored_raw())
        # The store back and saying 0: cleared, nothing turned off.
        self.broker.handlers.pop("settings.get", None)
        self._set_minutes(45)
        self.tile("on")
        self._set_minutes(0)
        self.now += dt.timedelta(hours=3)
        self.broker.calls.clear()
        self.assertEqual(worker.tick(), [])
        self.assertIsNone(self._stored_raw())
        self.assertEqual(self.switched(), [])

    def _pause_the_worker_at_its_setting_read(self, now_minutes):
        """Run a worker tick ``now_minutes`` from now in a thread, held at its
        settings read (outside the lock) until the returned ``go()``; ``go``
        returns the tick's result."""
        import datetime as dt
        import threading

        from device_control import appliances, worker
        entered, release = threading.Event(), threading.Event()
        real = appliances.auto_off_minutes
        result = []

        def slow():
            if threading.current_thread() is t:
                entered.set()
                release.wait(10)   # a read that hangs
            return real()
        p = patch("device_control.appliances.auto_off_minutes", side_effect=slow)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(release.set)
        when = self.now + dt.timedelta(minutes=now_minutes)
        t = threading.Thread(target=lambda: result.append(worker.tick(when)), daemon=True)
        t.start()
        self.assertTrue(entered.wait(5))

        def go():
            release.set()
            t.join(5)
            p.stop()
            return result[0]
        return go

    def test_a_manual_off_doesnt_wait_behind_a_slow_worker_read(self):
        """#76 lead ruling: the worker reads the setting outside the lock. While
        its read hangs, a guest's off from the Deck tab reaches HA at once;
        the worker then finds the deadline gone and sends nothing."""
        import time

        self.tile("on")
        go = self._pause_the_worker_at_its_setting_read(180)  # due
        self.broker.calls.clear()
        start = time.monotonic()
        self.tile("off")       # asserts the off was sent to HA
        waited = time.monotonic() - start
        self.assertLess(waited, 2, "the off waited behind the worker's read")
        self.assertEqual(go(), [])               # the worker found the deadline gone...
        self.assertEqual(self.pending(), {})
        self.assertEqual(self.switched(), [])    # ...and sent nothing

    def test_an_on_that_takes_the_lock_first_beats_a_due_worker_off(self):
        """#76 review: the reverse order of the race tests. The worker has read
        a due deadline and is still reading the setting when a guest's or an
        admin's on takes the lock first: the worker sees the deadline changed
        (or gone) and sends nothing; the on's countdown (or none) stands."""
        import datetime as dt

        for mode in ("guest", "admin"):
            with self.subTest(mode=mode):
                self._set_minutes(45)
                self.tile("on")
                go = self._pause_the_worker_at_its_setting_read(60)  # due
                self.now += dt.timedelta(minutes=1)  # the on's deadline differs
                self.broker.calls.clear()
                answer = self.call("set_heaters_fans", {"action": "on", "devices": "deck heaters"}, mode=mode)
                self.assertTrue(answer["ok"], answer)
                self.assertEqual(go(), [])
                self.assertEqual(self.switched(), [("switch", "turn_on", self.HEATERS)])
                expected = {} if mode == "admin" else {
                    self.HEATERS: (self.now + dt.timedelta(minutes=45)).isoformat()}
                self.assertEqual(self.pending(), expected)

    def test_a_guest_on_with_a_stale_zero_keeps_a_timer(self):
        """#76 review: the settings cache holds a stale 0 and the store can't
        confirm it. A guest's on (here while the worker is between reading a
        due deadline and taking the lock) is still timed, with the last value
        the store gave; the worker sees the new deadline and leaves it. Only
        the store's own 0 lets an on go untimed."""
        import datetime as dt

        from bdh_sdk.testing import FakeBroker
        from device_control import worker

        def down(p):
            raise FakeBroker.Error("unavailable", "hub restarting", status=503)
        self._set_minutes(45)
        self.assertEqual(self.tile("on").get("off_at"), self.clock(45))
        go = self._pause_the_worker_at_its_setting_read(60)  # due
        self.now += dt.timedelta(minutes=1)  # the on's deadline differs
        self.broker.on("settings.get", down)
        self._stale_zero()
        with self.assertLogs("device_control", "WARNING"):
            self.assertEqual(self.tile("on").get("off_at"), self.clock(45))
        saved = self._stored_raw()
        self.assertEqual(saved, {self.HEATERS: (self.now + dt.timedelta(minutes=45)).isoformat()})
        self.broker.calls.clear()
        self.assertEqual(go(), [])
        self.assertEqual(self._stored_raw(), saved)
        self.assertEqual(self.switched(), [])
        # Due: turned off, the store still down.
        self.now += dt.timedelta(minutes=45)
        self._stale_zero()
        self.assertEqual(worker.tick(), [self.HEATERS])
        # The store says 0: an on is untimed.
        self.broker.handlers.pop("settings.get")
        self._set_minutes(0)
        self.assertIsNone(self.tile("on").get("off_at"))
        self.assertIsNone(self._stored_raw())

    def test_a_cold_or_expired_settings_lookup_doesnt_hold_a_due_off(self):
        """#76 review: the settings store hangs while the SDK's cache is
        empty or expired (an ordinary lookup would retry for ~30 s). The
        worker's read has a total limit; past it the due heaters go off."""
        import datetime as dt
        import threading
        import time

        from bdh_sdk import settings as sdk_settings
        from device_control import worker
        hang = threading.Event()
        self.addCleanup(hang.set)

        def stuck(p):
            hang.wait(40)
            return {"found": True, "value": 45}
        for cache in ("cold", "expired"):
            with self.subTest(cache=cache):
                self.broker.handlers.pop("settings.get", None)
                self._set_minutes(45)
                self.tile("on")
                self.now += dt.timedelta(minutes=46)  # due
                self.broker.on("settings.get", stuck)
                sdk_settings._store.clear()
                if cache == "expired":
                    sdk_settings._store._cache[("device_control", "heater_auto_off_minutes")] = (
                        time.monotonic() - 60, (True, 45))
                self.broker.calls.clear()
                with patch("device_control.appliances.SETTING_READ_SECONDS", 0.5, create=True), \
                        self.assertLogs("device_control", "WARNING"):
                    start = time.monotonic()
                    self.assertEqual(worker.tick(), [self.HEATERS])
                    took = time.monotonic() - start
                self.assertLess(took, 2, "the due off waited on the settings read")
                self.assertEqual(self.switched(), [("switch", "turn_off", self.HEATERS)])
                self.assertIsNone(self._stored_raw())

    def test_a_failed_deadline_read_shows_no_time_but_keeps_the_controls(self):
        """#76 review: the Deck tab and voice's status poll answer with what
        HA said and no countdown when the deadlines can't be read (a fresh
        process: memory doesn't know them yet); fans never depend on them. The
        worker and the switch paths still see the failure. A process that
        knows its deadlines answers from memory, store or not."""
        import datetime as dt

        from device_control import appliances, worker
        self.tile("on")
        self.states[self.HEATERS] = {"state": "on", "attributes": {}}
        self.states["switch.powder_room_exhaust_fan"] = {"state": "on", "attributes": {}}
        with patch("device_control.appliances._stored", side_effect=RuntimeError("state store down")):
            self.assertEqual(self.tile_states()[self.HEATERS]["off_at"], "9:40 PM")
            self.assertEqual(worker.tick(), [])  # not due
        appliances._reset()  # a fresh process
        with patch("device_control.appliances._stored", side_effect=RuntimeError("state store down")):
            states = self.tile_states()
            self.assertEqual(states[self.HEATERS]["state"], "on")
            self.assertNotIn("off_at", states[self.HEATERS])
            self.assertEqual(states["switch.powder_room_exhaust_fan"]["state"], "on")
            self.assertEqual(self.call("list_heaters_fans", {"devices": "deck heaters"})["result"],
                             "Deck Heaters: on.")
            self.assertEqual(self.call("list_heaters_fans", {"devices": "powder room fan"})["result"],
                             "Powder Room Exhaust Fan: on.")
            # The worker knows none yet, and says so.
            with self.assertLogs("device_control", "WARNING"):
                self.assertEqual(worker.tick(), [])
            # A new countdown can't be written without reading the store's first.
            self.now += dt.timedelta(minutes=1)
            r = self.client.post(reverse("device_control_action"),
                                 data=json.dumps({"entity_id": self.HEATERS, "action": "on", "type": "switch"}),
                                 content_type="application/json")
            self.assertEqual(r.json()["error"], "Couldn't start the auto-off timer, so they're off again. Try again in a minute.")

    def _hold_the_worker_off(self):
        """Make the worker's due OFF block inside Home Assistant until
        released; record the order commands complete in."""
        import threading
        self.completed = []
        entered, release = threading.Event(), threading.Event()

        def ha(p):
            if p["service"] == "turn_off" and not entered.is_set():
                entered.set()
                release.wait(5)
            self.completed.append(p["service"])
            return [True, None]
        self.broker.on("ha.call_service", ha)
        return entered, release

    def _race(self, mode):
        """A worker OFF that's due, overlapped by a voice/screen ON in ``mode``."""
        import datetime as dt
        import threading
        import time

        from device_control import worker
        self.call("set_heaters_fans", {"action": "on", "devices": "deck heaters"})
        self.now += dt.timedelta(hours=2)  # due
        entered, release = self._hold_the_worker_off()
        out = {}
        tick = threading.Thread(target=lambda: out.setdefault("tick", worker.tick()))
        tick.start()
        self.assertTrue(entered.wait(5))
        on = threading.Thread(target=lambda: out.setdefault(
            "on", self.call("set_heaters_fans", {"action": "on", "devices": "deck heaters"}, mode=mode)))
        on.start()
        time.sleep(0.3)  # the ON is waiting for the worker, not racing it
        release.set()
        tick.join(5)
        on.join(5)
        return out

    def test_worker_off_cannot_erase_a_guests_new_countdown(self):
        """#76 review: the worker's due OFF and a guest's ON at the same time.
        The ON goes after the OFF, so the heaters end up on, and its fresh
        deadline survives the worker's write."""
        import datetime as dt
        out = self._race("guest")
        self.assertEqual(out["tick"], [self.HEATERS])
        self.assertTrue(out["on"]["ok"], out["on"])
        self.assertEqual(self.completed, ["turn_off", "turn_on"])
        self.assertEqual(self.pending(), {self.HEATERS: (self.now + dt.timedelta(hours=2)).isoformat()})

    def test_worker_off_cannot_cut_an_admins_on_short(self):
        out = self._race("admin")
        self.assertEqual(out["on"], {"ok": True, "result": "The Deck Heaters are on."})
        self.assertEqual(self.completed, ["turn_off", "turn_on"])
        self.assertEqual(self.pending(), {})

    def test_worker_clears_only_the_deadline_it_acted_on(self):
        """Compare-and-clear: a deadline replaced while the OFF was in flight is kept."""
        import datetime as dt

        from device_control import appliances, worker
        self.tile("on")
        self.now += dt.timedelta(hours=2)
        fresh = {}

        def ha(p):
            # The deadline is replaced in memory while the OFF is in flight
            # (a switch would wait for the worker's lock; this doesn't).
            fresh["at"] = self.now + dt.timedelta(hours=2)
            appliances._change(appliances._known[1], {self.HEATERS: fresh["at"]})
            return [True, None]
        self.broker.on("ha.call_service", ha)
        self.assertEqual(worker.tick(), [self.HEATERS])
        self.assertEqual(appliances.pending(), {self.HEATERS: fresh["at"]})
        self.assertTrue(appliances._flush(appliances._gen))  # what a switch does after the lock
        self.assertEqual(self._stored_raw(), {self.HEATERS: fresh["at"].isoformat()})

    def test_deck_tile_has_the_off_time_line(self):
        """The heaters' tile carries the (empty until pending) "On until" line;
        other on/off tiles don't. Its text is the server's (one wording)."""
        html = self.client.get(reverse("device_control")).content.decode()
        self.assertIn('class="dc-card-offat is-empty" id="offat-switchpatio_deck_heaters"', html)
        self.assertNotIn('id="offat-switchpowder_room_exhaust_fan"', html)
        self.assertIn("info.until", html)
        self.assertNotIn("Off at", html)

    def test_fans(self):
        self.assertEqual(self.call("set_heaters_fans", {"action": "on", "devices": "powder room fan"}),
                         {"ok": True, "result": "The Powder Room Exhaust Fan is on."})
        self.assertEqual(self.call("set_heaters_fans", {"action": "on", "devices": "ski room exhaust fan"})["result"],
                         "The Ski Room Exhaust Fan is on.")
        answer = self.call("set_heaters_fans", {"action": "on", "devices": "bathroom fan"})
        self.assertFalse(answer["ok"])
        self.assertIn("more than one floor", answer["error"])
        self.assertIn("Master Bathroom Exhaust Fan", answer["error"])
        self.assertEqual(self.switched(), [("switch", "turn_on", "switch.powder_room_exhaust_fan"),
                                           ("switch", "turn_on", "switch.ski_room_exhaust_fan")])
        self.assertEqual(self.pending(), {})  # fans have no auto-off
        # "Turn the bathroom fan off" picks the one that's on.
        self.states["switch.kids_bathroom_tub_exhaust_fan"] = {"state": "on", "attributes": {}}
        self.broker.calls.clear()
        self.assertEqual(self.call("set_heaters_fans", {"action": "off", "devices": "bathroom fan"})["result"],
                         "The Kids Bathroom Tub Exhaust Fan is off.")
        self.assertEqual(self.switched(), [("switch", "turn_off", "switch.kids_bathroom_tub_exhaust_fan")])
        self.assertEqual(self.call("set_heaters_fans", {"action": "off", "devices": "all the fans"})["result"],
                         "The Master Bathroom Exhaust Fan, Powder Room Exhaust Fan, Ski Room Exhaust Fan, "
                         "Kids Bathroom Toilet Exhaust Fan, Kids Bathroom Tub Exhaust Fan and "
                         "Basement Master Ensuite Exhaust Fan are off.")

    def test_status(self):
        self.states["switch.powder_room_exhaust_fan"] = {"state": "on", "attributes": {}}
        self.states[self.HEATERS] = {"state": "unavailable", "attributes": {}}
        self.assertEqual(self.call("list_heaters_fans")["result"],
                         "Deck: Deck Heaters unavailable. Upper Floor: Master Bathroom Exhaust Fan off. "
                         "Main Floor: Powder Room Exhaust Fan on, Ski Room Exhaust Fan off. Basement: Kids "
                         "Bathroom Toilet Exhaust Fan off, Kids Bathroom Tub Exhaust Fan off, Basement Master "
                         "Ensuite Exhaust Fan off.")
        self.assertEqual(self.call("list_heaters_fans", {"devices": "patio heater"})["result"],
                         "Deck Heaters: unavailable.")
        self.assertEqual(self.switched(), [])

    def test_unknown_and_excluded_names(self):
        for text in ("hot tub", "TV power socket", "deck sonos amp"):
            with self.subTest(text=text):
                answer = self.call("set_heaters_fans", {"action": "off", "devices": text})
                self.assertFalse(answer["ok"])
                self.assertIn("no heaters or fans called", answer["error"])
        self.assertEqual(self.switched(), [])

    def test_home_assistant_down(self):
        import datetime as dt

        from device_control import assistant
        self.broker.grants = ["settings.get", "tools.*", "state.*"]
        self.assertEqual(self.call("list_heaters_fans"), {"ok": False, "error": assistant.HEATERS_FANS_DOWN})
        with self.assertLogs("device_control", "WARNING"):
            self.assertEqual(self.call("set_heaters_fans", {"action": "on", "devices": "deck heaters"}),
                             {"ok": False, "error": assistant.HEATERS_FANS_DOWN})
        # #76 review: an ON that failed may still have reached HA, so it's
        # timed anyway (the worker's OFF is harmless if they're off).
        self.assertEqual(self.pending(), {self.HEATERS: (self.now + dt.timedelta(hours=2)).isoformat()})

    def test_worker_starts_only_in_the_server(self):
        from device_control import worker
        self.assertTrue(worker.should_start(["/usr/lib/python3/site-packages/bdh_sdk/runtime/__main__.py"]))
        self.assertFalse(worker.should_start(["manage.py", "test"]))
        with patch.dict(os.environ, {"BDH_DEVICE_CONTROL_WORKER": "0"}):
            self.assertFalse(worker.should_start(["/x/bdh_sdk/runtime/__main__.py"]))