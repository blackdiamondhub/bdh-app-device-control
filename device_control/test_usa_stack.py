"""TVs tab "Internet via USA" (#82) in a real browser, through the hub's real shell, proxy and broker
(code-review round 3, point 6).

    Chrome -> the hub's /apps/device_control/ shell (Django live server)
           -> the shell's iframe on the app port: the hub's real ASGI front door (PortDispatcher ->
              broker.proxy.app_proxy), served by uvicorn on that port
           -> this app, run by the real SDK runtime (``python -m bdh_sdk.runtime``) in its own process,
              with its own SQLite, its own settings and only the token the hub gave it
           -> its broker calls back to the hub's broker port (the same front door)
           -> netroutes -> UniFi

Only UniFi is faked: the hub's recorded Sun Peaks console (``netroutes.tests.fixtures.FakeConsole``),
patched in this process, where the hub runs. The supervisor is left out (the hub is told nothing
manages the install, so the proxy doesn't ask one to start it); everything between the browser and
the console is production code. Needs a hub with netroutes (BlackDiamondHub #617), Postgres (the
route lock), chromedriver, and uvicorn (the SDK runtime's server).
"""
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

from django.conf import settings
from django.db import connection
from django.test import override_settings, tag

HUB = all(importlib.util.find_spec(m) is not None for m in ("netroutes", "tests.selenium_helpers"))
try:
    HUB = HUB and importlib.util.find_spec("netroutes.tests") is not None
except ModuleNotFoundError:  # pragma: no cover
    HUB = False
UVICORN = importlib.util.find_spec("uvicorn") is not None
#: The build the (faked) supervisor runs and the hub admitted; any digest-shaped reference.
IMAGE = "ghcr.io/blackdiamondhub/bdh-app-device-control@sha256:" + "e2e0" * 16

if HUB:
    from django.utils import timezone
    from selenium.webdriver.support.ui import WebDriverWait

    from broker import remote
    from broker.models import AppInstall
    from broker.tests.base import admit, open_to_guests, reset_broker, supervisor_runs_installs
    from broker.tokens import token_for
    from netroutes.models import RouteOp
    from netroutes.tests.base import Setup
    from tests.selenium_helpers import SeleniumTestCase, login_via_browser, wait_for_paint
else:  # pragma: no cover - an older hub checkout
    class Setup:
        pass

    class SeleniumTestCase(unittest.TestCase):
        pass


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_listening(port, proc=None, timeout=60):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"exited with {proc.returncode}")
        try:
            with socket.create_connection(("127.0.0.1", port), 0.5):
                return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError(f"nothing listening on {port}")


class FrontDoor:
    """The hub's ASGI application (BlackDiamondHub.asgi, i.e. PortDispatcher) on ``ports``, one
    uvicorn server per port in its own thread, as daphne serves it on the hub."""

    def __init__(self, ports):
        import uvicorn

        from BlackDiamondHub.asgi import application

        self.servers, self.threads = [], []
        for port in ports:
            server = uvicorn.Server(uvicorn.Config(application, host="127.0.0.1", port=port, lifespan="off",
                                                   log_level="warning", access_log=False))
            thread = threading.Thread(target=server.run, daemon=True)
            thread.start()
            self.servers.append(server)
            self.threads.append(thread)
        for port in ports:
            wait_listening(port)

    def stop(self):
        for server in self.servers:
            server.should_exit = True
        for thread in self.threads:
            thread.join(10)

    @staticmethod
    def end_stray_connections():
        """Sync views and broker calls ran on the servers' worker threads, each with its own DB connection;
        those threads are gone, their connections not: end them, or the test DB can't be dropped."""
        with connection.cursor() as cur:
            cur.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                        "WHERE datname = current_database() AND pid <> pg_backend_pid()")


@tag("selenium")
@unittest.skipUnless(HUB, "needs the hub's netroutes app and Selenium helpers (BlackDiamondHub #617)")
class UsaThroughTheHubShellTests(Setup, SeleniumTestCase):
    """Skipped only on an older hub without netroutes. On a hub that has it, anything else missing fails
    the run loudly instead of skipping it (round 3 item 6): Chrome's driver comes from Selenium Manager
    as in every hub Selenium test, and uvicorn and Postgres must be there."""
    FRAME = ("id", "bdh-app-frame")

    @classmethod
    def setUpClass(cls):
        missing = [what for what, ok in (
            ("uvicorn (pip install 'bdh-sdk[runtime]' or uvicorn; the SDK's app-ci installs it)", UVICORN),
            ("Postgres (the hub's route lock)", connection.vendor == "postgresql")) if not ok]
        if missing:
            raise AssertionError("the real iframe tests can't run on this hub without: " + "; ".join(missing))
        cls.app_port, cls.broker_port = free_port(), free_port()
        # In app CI the hub also loads this app in-process; here the hub must run it as a container app
        # (it ignores an install that clashes with an in-process plugin of the same id).
        local = tuple(s for s in getattr(settings, "HUB_PLUGINS", ()) if s.id != "device_control")
        cls.ports = override_settings(APP_PORT_BASE=cls.app_port, APP_PORTS=1, BROKER_PORT=cls.broker_port,
                                      HUB_PLUGINS=local)
        cls.ports.enable()
        try:
            super().setUpClass()
            # The hub's own port (frame-ancestors on the app's pages) is the live server's.
            cls.hub_port = override_settings(HUB_PORT=cls.server_thread.port)
            cls.hub_port.enable()
            cls.door = FrontDoor([cls.app_port, cls.broker_port])
        except Exception:
            cls.ports.disable()
            raise

    @classmethod
    def tearDownClass(cls):
        door = getattr(cls, "door", None)
        if door:
            door.stop()
        if getattr(cls, "hub_port", None):
            cls.hub_port.disable()
        super().tearDownClass()
        cls.ports.disable()
        if door:
            door.end_stray_connections()

    def setUp(self):
        super().setUp()
        self.set_up_route()
        self.admin.set_password("testpassword")
        self.admin.save()
        # The install as the hub runs it: a container on the app port, its upstream the runtime below.
        self.upstream = free_port()
        AppInstall.objects.filter(pk=self.app.pk).update(
            runtime=AppInstall.CONTAINER, port=self.app_port, upstream=f"http://127.0.0.1:{self.upstream}",
            manifest=None, manifest_fetched_at=None, version="2.8.0b1")  # its real manifest is read below
        self.app.refresh_from_db()
        reset_broker()
        self.runtime = self.start_app()
        # The app's real manifest, read the way the hub reads it (signed), kept as verified against the
        # image a (faked) supervisor says it runs: no supervisor or Docker here, the rest is real.
        resp = remote.signed_request(self.app, "GET", "/_bdh/manifest", timeout=10, wake=False)
        self.assertEqual(resp.status_code, 200, resp.text[:300])
        # Admitted at that image, its token's generation minted for it (broker.tests.base.admit, as an install
        # records): the hub's execution checks (a container's token names one build) pass as on a real hub.
        self.app = admit(self.app, IMAGE, manifest=resp.json(), manifest_image=IMAGE,
                         manifest_fetched_at=timezone.now())
        reset_broker()
        supervisor_runs_installs(self)
        self.browser.get(self.live_server_url + "/accounts/login/")
        self.browser.delete_all_cookies()

    def start_app(self):
        data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, data, True)
        # Kept after the run (the runtime's own log, for a failure).
        log = open(os.path.join(tempfile.gettempdir(), f"dc-runtime-{self._testMethodName}.log"), "w+")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("DJANGO_", "DB_"))}
        env.update({
            "BDH_APP_ID": "device_control", "BDH_APP_TOKEN": token_for(self.app), "BDH_APP_VERSION": "2.8.0b1",
            "BDH_BROKER_URL": f"http://127.0.0.1:{self.broker_port}/_broker", "BDH_DATA_DIR": data,
            "BDH_STATIC_ROOT": os.path.join(data, "static"), "BDH_HOST": "127.0.0.1",
            "BDH_PORT": str(self.upstream), "BDH_SECRET_KEY": "e2e-" + os.urandom(8).hex(),
        })
        proc = subprocess.Popen([sys.executable, "-m", "bdh_sdk.runtime"], env=env, cwd=data,
                                stdout=log, stderr=subprocess.STDOUT)

        def stop():
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
            log.close()
        self.addCleanup(stop)
        try:
            wait_listening(self.upstream, proc)
        except RuntimeError:
            log.seek(0)
            raise AssertionError("the SDK runtime didn't start:\n" + log.read()[-4000:]) from None
        return proc

    # --- the page ------------------------------------------------------------------------------

    def open_tvs(self):
        """The hub shell, then into its iframe (the app, served through the hub's proxy) and its TVs tab."""
        b = self.browser
        b.get(f"{self.live_server_url}/apps/device_control/device_control/")
        wait_for_paint(b)
        try:
            frame = WebDriverWait(b, 20).until(lambda d: d.find_element(*self.FRAME))
        except Exception:
            raise AssertionError("no app frame in the shell: " + b.title + "\n"
                                 + b.find_element("tag name", "body").text[:1500]) from None
        src = frame.get_attribute("src")
        self.assertTrue(src.startswith(f"http://localhost:{self.app_port}/device_control/"), src)
        b.switch_to.frame(frame)
        WebDriverWait(b, 20).until(lambda d: d.find_elements("css selector", '[data-tab="tvs"]'))
        b.find_element("css selector", '[data-tab="tvs"]').click()
        return b

    def card(self, key):
        return self.browser.find_element("css selector", f'.dc-usa[data-usa-tv="{key.replace("_", "-")}"]')

    def wait_state(self, key, state, timeout=20):
        WebDriverWait(self.browser, timeout).until(
            lambda d: self.card(key).get_attribute("data-usa-state") == state,
            f"{key} never became {state} (is {self.card(key).get_attribute('data-usa-state')})")

    def note(self, key):
        return self.card(key).find_element("css selector", "[data-usa-note]").text

    def in_frame(self, script, *args):
        return self.browser.execute_async_script(script, *args)

    FETCH = """
        const [method, path, body, done] = arguments;
        const opts = {method, credentials: 'same-origin', headers: {'Content-Type': 'application/json'}};
        if (body) opts.body = JSON.stringify(body);
        fetch(path, opts).then(r => r.text().then(t => done([r.status, t])), e => done([0, String(e)]));"""

    # --- the tests -----------------------------------------------------------------------------

    def test_an_admin_turns_a_tv_on_and_off_through_the_real_shell_proxy_and_broker(self):
        login_via_browser(self.browser, self.live_server_url, "stefan")
        self.open_tvs()
        self.wait_state("office", "off")
        self.assertEqual(self.note("office"), "Off. Local internet.")
        self.assertEqual(self.card("living_room").get_attribute("data-usa-state"), "network")
        self.assertEqual(self.fake.writes(), [])

        # On: the shell mints the ticket (bdh.actionTicket -> /_bdh/tickets/action), the app sends it
        # through its broker client, the hub writes UniFi, reads it back and the page shows it.
        self.card("office").find_element("css selector", ".dc-toggle").click()
        self.wait_state("office", "on")
        self.assertEqual(self.note("office"), "On. Restart streaming apps.")
        self.assertEqual(len(self.fake.writes()), 1)
        op = RouteOp.objects.filter(kind="set").order_by("-pk").first()
        self.assertEqual((op.user_id, op.app_id, op.tv, op.on, op.state),
                         (self.admin.pk, "device_control", "office", True, "confirmed"))

        # A real status read, answered by the hub before the next write and delivered after it:
        # the page keeps what the write confirmed.
        b = self.browser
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
        b.execute_script("dcUsa.refresh()")
        WebDriverWait(b, 20).until(lambda d: d.execute_script("return !!(window.__held && window.__held.body)"))
        held = b.execute_script("return window.__held.body")
        self.assertEqual({t["key"]: t["state"] for t in held["tvs"]}["office"], "on")
        self.card("office").find_element("css selector", ".dc-toggle").click()
        self.wait_state("office", "off")
        self.assertGreater(b.execute_script("return dcUsa.state().minSeq"), held["seq"])
        b.execute_script("window.__held.release()")
        b.execute_script("return new Promise(r => setTimeout(r, 500))")
        self.wait_state("office", "off")
        self.assertEqual(self.note("office"), "Off. Local internet.")
        self.assertEqual(len(self.fake.writes()), 2)
        self.assertEqual(list(RouteOp.objects.filter(kind="set").order_by("pk").values_list("on", "state")),
                         [(True, "confirmed"), (False, "confirmed")])
        # The app never saw a MAC or the route.
        self.assertNotIn(self.fake_mac().lower(), json.dumps(held).lower())

    def test_signed_out_in_another_tab_the_next_toggle_is_refused(self):
        from django.contrib.sessions.models import Session

        from broker import visitor
        login_via_browser(self.browser, self.live_server_url, "stefan")
        b = self.open_tvs()
        self.wait_state("office", "off")
        b.execute_script("""
            const f = window.bdh.actionTicket; window.__mint = [];
            window.bdh.actionTicket = q => f(q).then(t => { window.__mint.push('ok'); return t; },
                                                     e => { window.__mint.push((e && e.code) || String(e)); throw e; });""")
        Session.objects.all().delete()           # signed out everywhere, the page still open
        visitor.clear()
        self.card("office").find_element("css selector", ".dc-toggle").click()
        WebDriverWait(b, 20).until(lambda d: d.execute_script("return window.__mint.length"))
        self.assertNotEqual(b.execute_script("return window.__mint[0]"), "ok")
        self.wait_state("office", "off")
        self.assertEqual(self.fake.writes(), [])
        self.assertFalse(RouteOp.objects.filter(kind="set").exists())
        # Nor can the signed-out page read the route: the hub's proxy no longer lets it reach the app at all
        # (device_control isn't shared with guests: the same 404 as an app that doesn't exist).
        b.set_script_timeout(20)
        self.assertEqual(self.in_frame(self.FETCH, "GET", "api/usa/", None)[0], 404)

    def test_a_guest_gets_no_usa_rows_and_the_api_refuses_them(self):
        open_to_guests(self, "device_control")
        b = self.open_tvs()
        WebDriverWait(b, 20).until(lambda d: d.find_elements("css selector", "#panel-tvs, [data-panel='tvs']"))
        self.assertEqual(b.find_elements("css selector", ".dc-usa"), [])
        self.assertEqual(b.find_elements("css selector", "#usa-config"), [])
        b.set_script_timeout(20)
        status = self.in_frame(self.FETCH, "GET", "api/usa/", None)
        self.assertEqual(status[0], 403, status)
        sent = self.in_frame(self.FETCH, "POST", "api/usa/set/",
                             {"tv": "office", "on": True, "request_id": "g1", "bdh_ticket": "x"})
        self.assertEqual(sent[0], 403, sent)
        # The hub was never asked to touch UniFi, nor a ticket minted for the guest.
        self.assertEqual(self.fake.opened, 0)
        self.assertFalse(RouteOp.objects.exists())
        b.switch_to.default_content()
        minted = b.execute_async_script("""
            const done = arguments[0];
            const csrf = (document.cookie.match(/csrftoken=([^;]+)/) || [])[1] || '';
            fetch('/_bdh/tickets/action', {method: 'POST', credentials: 'same-origin',
                headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
                body: JSON.stringify({app_id: 'device_control', op: 'network_routes.set',
                                      args: {route: 'tvs_via_usa', tv: 'office', on: true}, request_id: 'g2'})})
              .then(r => r.text().then(t => done([r.status, t])), e => done([0, String(e)]));""")
        self.assertIn(minted[0], (403, 404), minted)

    def test_a_stalled_tunnel_check_still_shows_the_tvs(self):
        """Round 3 item 5, stacked: UniFi answers the route but its VPN-health endpoint hangs on every read.
        The hub cuts the health read at its own bound and still answers the TV states inside the page's
        8 s, so the first status read draws them (no failed read, no retry) with the tunnel unknown."""
        from netroutes import core
        from netroutes.tests import fixtures as fx
        from netroutes.unifi import UnifiError

        route = self.fake.route()  # Office on, as a confirmed toggle leaves it
        route["enabled"], route["target_devices"] = True, [{"client_mac": fx.OFFICE, "type": "CLIENT"}]
        fake = self.fake

        def stalled():
            time.sleep(max(0.0, (fake.deadline or time.monotonic()) - time.monotonic()))
            raise UnifiError("unifi_timeout")
        fake.vpn_connections = stalled  # every read, not just the first
        self.assertLess(core.STATUS_ROUTES_S + core.STATUS_HEALTH_S, 8.0 - 1.0)
        login_via_browser(self.browser, self.live_server_url, "stefan")
        b = self.open_tvs()
        b.set_script_timeout(20)
        first = b.execute_async_script("""
            const done = arguments[0];
            dcUsa.ready.then(() => done(dcUsa.state()), e => done({error: String(e)}));""")
        self.assertTrue(first.get("ready"), first)
        # The first result was a status, not a failed read (a failed read leaves ``last`` empty).
        self.assertEqual((first["last"] or {}).get("route_state"), "ok", first)
        self.assertEqual(first["last"]["tunnel"], "unknown")
        self.wait_state("office", "on", timeout=3)
        self.assertEqual(self.note("office"), "On.")
        self.assertEqual(self.card("master_bedroom").get_attribute("data-usa-state"), "off")
        banner = b.find_element("id", "usa-banner")
        self.assertEqual(banner.get_attribute("data-usa-tunnel"), "unknown")

    def fake_mac(self):
        from netroutes.tests import fixtures as fx
        return fx.OFFICE
