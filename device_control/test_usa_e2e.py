"""TVs tab "Internet via USA" (#82), end to end against the hub's real broker (code-review point 8).

    the hub mints an action ticket (/_bdh/tickets/action, as bdh.actionTicket does for the iframe)
 -> the hub signs the request to the app (X-BDH-Identity, as the app proxy does)
 -> the SDK's IdentityMiddleware -> this app's usa_set view -> bdh_sdk.network_routes
 -> the SDK's broker Client -> the hub's /_broker/rpc/network_routes.* -> netroutes -> UniFi

UniFi is the hub's recorded Sun Peaks console (netroutes.tests.fixtures.FakeConsole). Only the last hop
is faked. This needs the hub's netroutes app (BlackDiamondHub #617); on an older hub checkout it skips.
The live acceptance run waits for Stefan's UniFi key (#82).
"""
import importlib.util
import json
import os
import unittest
from unittest import mock

from django.db import connection
from django.test import Client, RequestFactory, TestCase, tag
from django.urls import reverse

HUB = importlib.util.find_spec("netroutes") is not None and importlib.util.find_spec("netroutes.tests") is not None

if HUB:
    from bdh_sdk import network_routes as nr
    from bdh_sdk import rpc
    from bdh_sdk.identity import IdentityMiddleware, signed_headers
    from broker import ticket_views, visitor
    from broker.tests.base import auth
    from broker.tokens import signing_tokens
    from django.contrib.auth import get_user_model
    from django.middleware.csrf import CSRF_SESSION_KEY, _get_new_csrf_string
    from netroutes.models import RouteOp
    from netroutes.tests import fixtures as fx
    from netroutes.tests.base import Setup

    from . import usa

    class HubBroker(rpc.Client):
        """The SDK's own broker client (its parsing and maybe-sent rules), sent through Django's test
        client to the hub's broker port instead of a socket."""

        def __init__(self, install):
            super().__init__("http://172.17.0.1:8099/_broker", "unused")
            self.install = install
            self.calls = []

        def _send(self, op, body, timeout):
            self.calls.append(op)
            self.install.refresh_from_db()
            resp = Client().post(f"/_broker/rpc/{op}", body, content_type="application/json",
                                 SERVER_PORT="8099", HTTP_AUTHORIZATION=auth(self.install))
            return rpc._parse(resp.status_code, resp.content)
else:  # pragma: no cover - an older hub checkout
    class Setup:
        pass


# The hub serialises toggles with a Postgres advisory lock, so this runs in app CI's Postgres job (the
# live-server one, tagged selenium), not on the unit job's in-memory SQLite.
@tag("selenium")
@unittest.skipUnless(HUB, "needs the hub's netroutes app (BlackDiamondHub #617)")
@unittest.skipUnless(connection.vendor == "postgresql", "the hub's route lock needs Postgres")
class UsaEndToEndTests(Setup, TestCase):
    ORIGIN = "http://testserver"

    def setUp(self):
        super().setUp()
        self.set_up_route()
        ticket_views.limiter.reset()
        self.addCleanup(ticket_views.limiter.reset)
        self.broker = HubBroker(self.app)
        nr.set_backend(nr_backend(self.broker))
        self.addCleanup(nr.set_backend, None)
        self.token = signing_tokens(self.app)[0][0]
        env = mock.patch.dict(os.environ, {"BDH_APP_TOKEN": self.token})
        env.start()
        self.addCleanup(env.stop)
        self.page = self.page_for(self.admin)

    # The hub side: the shell's session and its ticket mint.
    def page_for(self, user):
        page = Client(enforce_csrf_checks=True)
        page.force_login(user)
        session = page.session
        page.csrf = _get_new_csrf_string()
        session[CSRF_SESSION_KEY] = page.csrf
        session.save()
        return page

    def action_ticket(self, tv="office", on=True, rid="r1", page=None):
        page = page or self.page
        resp = page.post("/_bdh/tickets/action", json.dumps({
            "app_id": "device_control", "op": "network_routes.set",
            "args": {"route": usa.ROUTE, "tv": tv, "on": on}, "request_id": rid}),
            content_type="application/json", HTTP_X_CSRFTOKEN=page.csrf, HTTP_ORIGIN=self.ORIGIN,
            HTTP_SEC_FETCH_SITE="same-origin")
        return resp

    # The hub's app proxy: sign the visitor's request to the app.
    def signed(self, page, method, path, body=None, headers=None):
        sk = page.session.session_key
        ident = visitor.principal(sk, "testserver").ident
        headers = headers or signed_headers(self.token, method, path, identity=ident)
        rf = RequestFactory()
        if method == "POST":
            req = rf.post(path, json.dumps(body), content_type="application/json", headers=headers)
        else:
            req = rf.get(path, headers=headers)
        req._dont_enforce_csrf_checks = True  # the app's own CSRF is tested in test_usa
        return req, headers

    def to_app(self, req):
        view = usa.usa_set if req.method == "POST" else usa.usa_status
        return IdentityMiddleware(view)(req)

    def post_set(self, ticket, tv="office", on=True, rid="r1", page=None, headers=None):
        req, headers = self.signed(page or self.page, "POST", reverse("device_control_usa_set"),
                                   {"tv": tv, "on": on, "request_id": rid, "bdh_ticket": ticket}, headers)
        return self.to_app(req), headers

    def test_an_admin_turns_a_tv_on_through_the_hub(self):
        minted = self.action_ticket()
        self.assertEqual(minted.status_code, 200, minted.content)
        resp, _ = self.post_set(minted.json()["ticket"])
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(json.loads(resp.content)["result"], "confirmed")
        self.assertEqual(len(self.fake.writes()), 1)
        op = RouteOp.objects.filter(kind="set").order_by("-pk").first()
        self.assertEqual((op.user_id, op.app_id, op.tv, op.on), (self.admin.pk, "device_control", "office", True))
        # The status read the page makes next, through the same path.
        req, _ = self.signed(self.page, "GET", reverse("device_control_usa"))
        status = json.loads(self.to_app(req).content)
        self.assertEqual(status["route_state"], "ok")
        self.assertEqual({tv["key"]: tv["state"] for tv in status["tvs"]}["office"], "on")
        self.assertNotIn(fx.OFFICE.lower(), json.dumps(status).lower())
        self.assertEqual(self.broker.calls, ["network_routes.set", "network_routes.status"])

    def test_a_guest_is_refused_before_the_hub_is_asked(self):
        guest = get_user_model().objects.create_user("e2e_guest")
        page = self.page_for(guest)
        with mock.patch("hub.guest_access.guest_can_use", return_value=True):
            minted = self.action_ticket(page=page)
        self.assertEqual((minted.status_code, minted.json()["error"]), (403, "not_admitted"))
        # Even with an admin's ticket in hand, a guest's signed request stops at the app.
        ticket = self.action_ticket().json()["ticket"]
        resp, _ = self.post_set(ticket, page=page)
        self.assertEqual((resp.status_code, json.loads(resp.content)["error"]), (403, "admin_only"))
        req, _ = self.signed(page, "GET", reverse("device_control_usa"))
        self.assertEqual(self.to_app(req).status_code, 403)
        self.assertEqual(self.broker.calls, [])
        self.assertEqual(self.fake.opened, 0)

    def test_a_replayed_signature_is_refused_by_the_app(self):
        ticket = self.action_ticket().json()["ticket"]
        resp, headers = self.post_set(ticket)
        self.assertEqual(resp.status_code, 200, resp.content)
        again, _ = self.post_set(ticket, headers=headers)
        self.assertEqual(again.status_code, 403)
        self.assertEqual(self.broker.calls, ["network_routes.set"])
        self.assertEqual(len(self.fake.writes()), 1)

    def test_a_replayed_ticket_is_refused_by_the_hub(self):
        ticket = self.action_ticket().json()["ticket"]
        first, _ = self.post_set(ticket)
        self.assertEqual(json.loads(first.content)["result"], "confirmed")
        # A fresh signature (a new request from the page) with the spent ticket.
        again, _ = self.post_set(ticket)
        self.assertEqual((again.status_code, json.loads(again.content)["error"]), (400, "bad_ticket"))
        self.assertEqual(len(self.fake.writes()), 1)
        # Nor can the ticket be pointed at another TV or the other way.
        for n, (tv, on) in enumerate((("master_bedroom", True), ("office", False))):
            rid = f"r{n + 2}"
            resp, _ = self.post_set(self.action_ticket(rid=rid).json()["ticket"], tv=tv, on=on, rid=rid)
            self.assertEqual(json.loads(resp.content)["error"], "bad_ticket", (tv, on))
        self.assertEqual(len(self.fake.writes()), 1)


def nr_backend(client):
    return rpc.NetworkRoutesBackend(client)
