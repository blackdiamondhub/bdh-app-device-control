"""The Deck tab's heaters and the Fans tab's exhaust fans, for the assistant.

Both are plain on/off switches. Matching is shared with the blinds and lights
(:mod:`device_control.matching`): "deck heater", "patio heaters" and "outdoor
heaters" find the Deck Heaters; "powder room fan" finds that exhaust fan and
"bathroom fan" (several floors) asks which.

Devices flagged ``auto_off`` (the deck heaters) that anyone but an admin turns
on, by voice, from the Deck tab or from the floor plan, go off again after the
``heater_auto_off_minutes`` setting (:func:`after_switch`). Turning them on again
restarts the countdown; turning them off, or an admin turning them on, clears it.
The deadline is kept in the app's state, so a restart doesn't lose it, and
:mod:`device_control.worker` turns the device off when it is due.
"""
import datetime as dt
import logging
import threading
import time

from bdh_sdk.settings import app_setting, strict
from bdh_sdk.storage import app_state

from .device_config import DECK_DEVICES, FAN_DEVICES
from .ha_client import HA_ERRORS, call_service, get_entity_states
from .matching import Ambiguous, Catalog, NoMatch  # noqa: F401

logger = logging.getLogger(__name__)

APP = "device_control"
AUTO_OFF_SETTING = "heater_auto_off_minutes"
DEFAULT_AUTO_OFF_MINUTES = 120
#: app_state key: entity_id -> ISO time it goes off.
AUTO_OFF_KEY = "auto_off"

GROUPS = {**DECK_DEVICES, **FAN_DEVICES}
# Words that never tell these devices apart. Not "heater"/"fan": they tell the two kinds apart.
DEVICE_WORDS = frozenset({"exhaust", "switch", "device", "power"})
FLOOR_ALIASES = {
    "Deck": ("deck", "patio", "outdoor", "outdoors", "outside", "exterior", "terrace"),
    "Upper Floor": ("upper floor", "upstairs", "top floor", "upper level"),
    "Main Floor": ("main floor", "main level", "ground floor"),
    "Basement": ("basement", "downstairs", "lower floor", "lower level"),
}
ROOM_ALIASES = {
    "heat": ("deck heaters",),
    "heating": ("deck heaters",),
    "deck heat": ("deck heaters",),
    "patio heat": ("deck heaters",),
    "outdoor heat": ("deck heaters",),
    "outside heat": ("deck heaters",),
    "heat lamp": ("deck heaters",),
}

CATALOG = Catalog("heaters or fans", GROUPS, device_words=DEVICE_WORDS,
                  floor_aliases=FLOOR_ALIASES, room_aliases=ROOM_ALIASES)
AUTO_OFF_IDS = frozenset(d["entity_id"] for devices in GROUPS.values() for d in devices if d.get("auto_off"))


def devices():
    """Every heater and fan as dicts in page order (``label`` is unique)."""
    return CATALOG.items()


def resolve(text, *, strict=True):
    return CATALOG.resolve(text, strict=strict)


def states(items):
    return get_entity_states([d["entity_id"] for d in items])


def is_on(state):
    return bool(state) and state.get("state") == "on"


def switch(device, on):
    """Turn ``device`` on or off; returns (ok, error)."""
    domain = device["entity_id"].split(".", 1)[0]
    return call_service(domain, "turn_on" if on else "turn_off", device["entity_id"])


# ---------------------------------------------------------------- auto-off

def auto_off_minutes():
    """Minutes a heater a guest turned on stays on; 0 means it isn't turned off."""
    try:
        value = int(app_setting(APP, AUTO_OFF_SETTING, DEFAULT_AUTO_OFF_MINUTES, cast=int))
    except (TypeError, ValueError):
        return DEFAULT_AUTO_OFF_MINUTES
    return max(0, value)


def _now(now=None):
    from django.utils import timezone

    return timezone.localtime(now or timezone.now())


#: Orders every auto-off device's switching and its deadline as one step:
#: the screen routes, voice and the worker hold it across the Home Assistant
#: command and the deadline's compare-and-set, so a due OFF can't erase a
#: fresh countdown or cut a new ON short. Nothing else happens under it: the
#: setting is read before it's taken, and the worker reads the setting and the
#: deadlines outside it and re-checks the deadline once it has it, so a manual
#: switch never waits behind a slow read. Reads for display don't write. One
#: server process runs the routes and the worker (worker.should_start), so a
#: process lock covers them all.
_LOCK = threading.RLock()

#: switch_timed errors. A guest's ON whose deadline couldn't be saved: off again.
NO_TIMER = "Couldn't start the auto-off timer, so they're off again. Try again in a minute."
#: ... and turning it off again failed too: it is on with no timer.
NO_TIMER_STILL_ON = ("Couldn't start the auto-off timer, so they'll stay on. "
                     "Please turn them off when you're done.")
#: An admin's ON whose old (guest) deadline couldn't be cleared.
OLD_TIMER_KEPT = ("They're on, but an earlier auto-off timer couldn't be cleared, "
                  "so they may still turn off on it. Try again in a minute.")
#: Errors after which the device is on.
STILL_ON = frozenset({NO_TIMER_STILL_ON, OLD_TIMER_KEPT})
TIMER_ERRORS = STILL_ON | {NO_TIMER}


def _stored():
    raw = app_state(APP).get(AUTO_OFF_KEY) or {}
    return {eid: dt.datetime.fromisoformat(at) for eid, at in raw.items()}


def pending():
    """entity_id -> aware datetime it goes off. With the setting at 0 nothing
    is pending. Never writes: deadlines left from before the setting went to 0
    are cleared by the worker, under the lock (:func:`enforce_auto_off`)."""
    if not auto_off_minutes():
        return {}
    return _stored()


def pending_for_display(entity_ids=None):
    """:func:`pending` for the status polls and voice's status: {} when
    ``entity_ids`` has no auto-off device, and {} (no countdown shown) when the
    deadlines can't be read, so a store problem doesn't take the controls
    down. The worker and the switch paths use :func:`pending` and see it."""
    if entity_ids is not None and not any(e in AUTO_OFF_IDS for e in entity_ids):
        return {}
    try:
        return pending()
    except Exception:  # noqa: BLE001
        logger.warning("Couldn't read the auto-off deadlines; showing none", exc_info=True)
        return {}


def _save(due):
    if due:
        app_state(APP).set(AUTO_OFF_KEY, {eid: at.isoformat() for eid, at in due.items()})
    else:
        app_state(APP).delete(AUTO_OFF_KEY)


def schedule_off(entity_id, now=None, minutes=None):
    """Turn ``entity_id`` off after ``minutes`` (default: the setting, read
    before taking the lock); returns when, or None (no auto-off)."""
    if minutes is None:
        minutes = auto_off_minutes()
    with _LOCK:
        if not minutes:
            cancel_off(entity_id)
            return None
        at = _now(now) + dt.timedelta(minutes=minutes)
        due = _stored()
        due[entity_id] = at
        _save(due)
        return at


def cancel_off(entity_id):
    """Clear ``entity_id``'s deadline, whatever the setting says (raises if the store fails)."""
    with _LOCK:
        due = _stored()
        if due.pop(entity_id, None) is not None:
            _save(due)


def after_switch(entity_id, on, admin, minutes=None):
    """The one auto-off rule, after ``entity_id`` was switched successfully.

    On, by anyone but an admin: (re)start its countdown. Off, or on by an
    admin: nothing pending. Returns the off time, or None. Devices without
    ``auto_off`` are left alone. Raises if the deadline can't be saved;
    callers switch through :func:`switch_timed`, which handles that.
    ``minutes``: the setting, if already read."""
    if entity_id not in AUTO_OFF_IDS:
        return None
    if on and not admin:
        return schedule_off(entity_id, minutes=minutes)
    cancel_off(entity_id)
    return None


def switch_timed(entity_id, on, admin, send, undo=None):
    """Switch ``entity_id`` and apply :func:`after_switch` as one step.

    ``send(turn_on)`` sends the Home Assistant command and returns
    ``(ok, error)`` (it may raise ``HA_ERRORS``); ``undo()`` turns it off
    again after a failed ON (default ``send(False)``; give it its own time
    budget). Returns ``(ok, error, at)``, ``at`` the off time or None. For an
    auto-off device this holds the lock the worker holds, so the two can't
    interleave. The deadline write is tried twice. If it still fails:

    - a guest's ON is turned off again: :data:`NO_TIMER`, or
      :data:`NO_TIMER_STILL_ON` if that fails too;
    - an admin's ON is on but may still go off on an old deadline:
      :data:`OLD_TIMER_KEPT`;
    - an OFF is done (a deadline left behind only turns off what's off).
    """
    if entity_id not in AUTO_OFF_IDS:
        ok, err = send(on)
        return ok, err, None
    # The setting is read before the lock: only the switch and the deadline
    # write happen under it.
    minutes = auto_off_minutes() if on and not admin else None
    with _LOCK:
        ok, err = send(on)
        if not ok:
            return False, err, None
        for attempt in (1, 2):
            try:
                return True, None, after_switch(entity_id, on, admin=admin, minutes=minutes)
            except Exception:  # noqa: BLE001 - the state store, whatever failed
                logger.warning("Couldn't update the auto-off of %s (try %d)", entity_id, attempt,
                               exc_info=True)
        if not on:
            return True, None, None
        if admin:
            logger.error("%s is on, but its old auto-off couldn't be cleared", entity_id)
            return False, OLD_TIMER_KEPT, None
        logger.error("No auto-off saved for %s; turning it off again", entity_id)
        try:
            back, back_err = (undo or (lambda: send(False)))()
        except HA_ERRORS as exc:
            back, back_err = False, exc
        if not back:
            logger.error("Couldn't turn %s off again (%s): it is on with no auto-off", entity_id, back_err)
            return False, NO_TIMER_STILL_ON, None
        return False, NO_TIMER, None


def off_at(entity_id, state, due=None):
    """"8:25 PM" while ``entity_id`` is on with an auto-off pending, else None.
    ``due`` is :func:`pending` (pass it in when asking about several)."""
    if entity_id not in AUTO_OFF_IDS or not is_on(state):
        return None
    at = (pending() if due is None else due).get(entity_id)
    return clock(at) if at is not None else None


def enforce_auto_off(now=None):
    """Turn off what's due; returns the entity ids turned off. Failures are retried next time.

    Fails safe: a due deadline is enforced unless the settings store itself
    (not the SDK's cache) says the auto-off is 0; only then are the deadlines
    cleared, without turning anything off. A failed or slow settings read
    still turns the heaters off on time.

    The setting and the deadlines are read outside :data:`_LOCK`, so a guest's
    or admin's switch never waits behind them. Under the lock, per device,
    only the deadline is re-checked (it must be the one read) before the OFF
    and cleared after it (compare-and-clear), so a countdown restarted or
    cancelled meanwhile wins."""
    due = _stored()
    if not due:
        return []
    if _setting_says_off():
        cleared = []
        with _LOCK:
            fresh = _stored()
            for eid, at in due.items():
                if fresh.get(eid) == at:
                    fresh.pop(eid)
                    cleared.append(eid)
            if cleared:
                _save(fresh)
        if cleared:
            logger.info("Auto-off is off: cleared the pending deadlines (%s)", ", ".join(cleared))
        return []
    now = _now(now)
    done = []
    for eid, at in due.items():
        if at > now:
            continue
        with _LOCK:
            fresh = _stored()
            if fresh.get(eid) != at:
                continue  # restarted or cancelled since it was read
            domain = eid.split(".", 1)[0]
            try:
                ok, err = call_service(domain, "turn_off", eid)
            except HA_ERRORS as exc:
                ok, err = False, exc
            if not ok:
                logger.warning("Auto-off of %s failed (%s); will retry", eid, err)
                continue
            logger.info("Auto-off: turned %s off", eid)
            done.append(eid)
            after = _stored()
            if after.get(eid) == at:
                after.pop(eid)
                _save(after)
    return done


#: How long the worker waits for the settings store to confirm a 0.
CONFIRM_SECONDS = 5.0


def _setting_says_off():
    """True only when the settings store, read now, says the auto-off is 0.

    The cached setting answers first; a 0 there is confirmed with the store
    itself (``strict``), since a poll that read 0 can land in the cache after
    the timer was turned back on. A failed or slow read counts as "not off":
    the deadlines are kept and enforced (turning the heaters off on schedule
    is the safe outcome). Called outside :data:`_LOCK`."""
    try:
        if auto_off_minutes():
            return False
        with strict(deadline=time.monotonic() + CONFIRM_SECONDS):
            minutes = auto_off_minutes()
    except Exception:  # noqa: BLE001 - SettingsUnavailable, a broker error: fail safe
        logger.warning("Couldn't confirm the auto-off is off; enforcing the deadlines", exc_info=True)
        return False
    if minutes:
        logger.info("The auto-off is %d min, not 0 (an old cached value): keeping the deadlines", minutes)
    return not minutes


def until(value):
    """"On until 8:25 PM": the one wording for a pending auto-off, on every
    screen (tile, plan, phone panel, titles, toasts). ``value`` is a datetime
    or a :func:`clock` string."""
    return f"On until {value if isinstance(value, str) else clock(value)}"


def clock(value):
    """"9 PM", "9:40 PM" in local time."""
    value = _now(value)
    hour = value.hour % 12 or 12
    ampm = "AM" if value.hour < 12 else "PM"
    return f"{hour} {ampm}" if value.minute == 0 else f"{hour}:{value.minute:02d} {ampm}"
