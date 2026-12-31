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

from bdh_sdk.settings import app_setting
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
#: command and the state write, so a due OFF can't erase a fresh countdown or
#: cut a new ON short. One server process runs the routes and the worker
#: (worker.should_start), so a process lock covers them all.
_LOCK = threading.RLock()

#: switch_timed errors: the heater went on but no deadline could be saved.
NO_TIMER = "Couldn't start the auto-off timer, so they're off again. Try again in a minute."
NO_TIMER_STILL_ON = "Couldn't start the auto-off timer. Please turn them off when you're done."


def _stored():
    raw = app_state(APP).get(AUTO_OFF_KEY) or {}
    return {eid: dt.datetime.fromisoformat(at) for eid, at in raw.items()}


def pending():
    """entity_id -> aware datetime it goes off. With the setting at 0 nothing
    is pending: deadlines saved before it was turned off are dropped."""
    due = _stored()
    if due and not auto_off_minutes():
        try:
            app_state(APP).delete(AUTO_OFF_KEY)
        except Exception:  # noqa: BLE001 - they're ignored either way
            logger.warning("Couldn't clear the auto-off deadlines", exc_info=True)
        return {}
    return due


def _save(due):
    if due:
        app_state(APP).set(AUTO_OFF_KEY, {eid: at.isoformat() for eid, at in due.items()})
    else:
        app_state(APP).delete(AUTO_OFF_KEY)


def schedule_off(entity_id, now=None):
    """Turn ``entity_id`` off after the setting's minutes; returns when, or None (no auto-off)."""
    minutes = auto_off_minutes()
    if not minutes:
        cancel_off(entity_id)
        return None
    at = _now(now) + dt.timedelta(minutes=minutes)
    due = pending()
    due[entity_id] = at
    _save(due)
    return at


def cancel_off(entity_id):
    due = pending()
    if due.pop(entity_id, None) is not None:
        _save(due)


def after_switch(entity_id, on, admin):
    """The one auto-off rule, after ``entity_id`` was switched successfully.

    On, by anyone but an admin: (re)start its countdown. Off, or on by an
    admin: nothing pending. Returns the off time, or None. Devices without
    ``auto_off`` are left alone. Raises if the deadline can't be saved;
    callers switch through :func:`switch_timed`, which handles that."""
    if entity_id not in AUTO_OFF_IDS:
        return None
    if on and not admin:
        return schedule_off(entity_id)
    cancel_off(entity_id)
    return None


def switch_timed(entity_id, on, admin, send):
    """Switch ``entity_id`` and apply :func:`after_switch` as one step.

    ``send(turn_on)`` sends the Home Assistant command and returns
    ``(ok, error)`` (it may raise ``HA_ERRORS``). Returns ``(ok, error, at)``,
    ``at`` the off time or None. For an auto-off device this holds the lock
    the worker holds, so the two can't interleave. A guest's ON is only
    reported done once its deadline is saved: if that fails it is turned off
    again and the answer is :data:`NO_TIMER` (or :data:`NO_TIMER_STILL_ON`)."""
    if entity_id not in AUTO_OFF_IDS:
        ok, err = send(on)
        return ok, err, None
    with _LOCK:
        ok, err = send(on)
        if not ok:
            return False, err, None
        for attempt in (1, 2):
            try:
                return True, None, after_switch(entity_id, on, admin=admin)
            except Exception:  # noqa: BLE001 - the state store, whatever failed
                if not (on and not admin):
                    # Off (or an admin's on): nothing to time. A stale deadline
                    # left behind only ever turns it off.
                    logger.warning("Couldn't clear the auto-off of %s", entity_id, exc_info=True)
                    return True, None, None
                logger.warning("Couldn't save the auto-off of %s (try %d)", entity_id, attempt,
                               exc_info=True)
        logger.error("No auto-off saved for %s; turning it off again", entity_id)
        try:
            back, back_err = send(False)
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

    Holds :data:`_LOCK` across the OFF and the state write, and clears only
    the deadline it acted on (compare-and-clear), so a countdown restarted
    meanwhile survives."""
    with _LOCK:
        due = pending()
        if not due:
            return []
        now = _now(now)
        done = []
        for eid, at in list(due.items()):
            if at > now:
                continue
            domain = eid.split(".", 1)[0]
            try:
                ok, err = call_service(domain, "turn_off", eid)
            except HA_ERRORS as exc:
                ok, err = False, exc
            if not ok:
                logger.warning("Auto-off of %s failed (%s); will retry", eid, err)
                continue
            logger.info("Auto-off: turned %s off", eid)
            done.append((eid, at))
        if done:
            fresh = _stored()
            cleared = [eid for eid, at in done if fresh.get(eid) == at]
            for eid in cleared:
                fresh.pop(eid)
            if cleared:
                _save(fresh)
        return [eid for eid, _at in done]


def clock(value):
    """"9 PM", "9:40 PM" in local time."""
    value = _now(value)
    hour = value.hour % 12 or 12
    ampm = "AM" if value.hour < 12 else "PM"
    return f"{hour} {ampm}" if value.minute == 0 else f"{hour}:{value.minute:02d} {ampm}"
