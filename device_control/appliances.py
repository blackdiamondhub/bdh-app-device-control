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
    """The setting as :func:`app_setting` answers it (from the SDK's cache
    unless inside ``strict``); use :func:`read_minutes` to decide anything."""
    try:
        value = int(app_setting(APP, AUTO_OFF_SETTING, DEFAULT_AUTO_OFF_MINUTES, cast=int))
    except (TypeError, ValueError):
        return DEFAULT_AUTO_OFF_MINUTES
    return max(0, value)


#: Total time limits, in seconds, for the auto-off's reads: retries, a cold
#: or expired SDK cache and the broker's refresh included. Past the limit the
#: read counts as failed.
SETTING_READ_SECONDS = 3.0   # the worker's read of the setting
STATE_READ_SECONDS = 3.0     # the worker's and the polls' read of the deadlines
SWITCH_READ_SECONDS = 1.5    # each read before a switch (inside its HA budget)

#: The last value the settings store itself gave (None: none yet).
_last_minutes = None


def read_minutes(seconds=SETTING_READ_SECONDS):
    """The setting read from the store now (never the SDK's cache), within
    ``seconds`` in all; None when it couldn't be read in time. Only this
    answer may clear or skip a deadline."""
    global _last_minutes
    try:
        with strict(deadline=time.monotonic() + seconds):
            minutes = auto_off_minutes()
    except Exception:  # noqa: BLE001 - SettingsUnavailable, a timeout, a broker error
        logger.warning("Couldn't read the auto-off setting within %.1f s", seconds, exc_info=True)
        return None
    _last_minutes = minutes
    return minutes


def current_minutes(seconds=SWITCH_READ_SECONDS):
    """``(minutes, authoritative)``. Without an answer from the store in
    ``seconds``: the last value it gave if that wasn't 0, else the default,
    never 0 (an unconfirmed 0 never turns the auto-off off)."""
    minutes = read_minutes(seconds)
    if minutes is not None:
        return minutes, True
    return (_last_minutes or DEFAULT_AUTO_OFF_MINUTES), False


def _now(now=None):
    from django.utils import timezone

    return timezone.localtime(now or timezone.now())


#: Orders every auto-off device's switching and its deadline as one step: the
#: screen routes, voice and the worker hold it across the Home Assistant
#: command and the deadline's compare-and-set, so a due OFF can't erase a
#: fresh countdown or cut a new ON short. Nothing else happens under it: the
#: setting and the deadlines are read (each within a time limit) before it's
#: taken, and the comparison under it is in memory (:func:`_current`), so a
#: manual switch never waits behind a read. One server process runs the
#: routes and the worker (worker.should_start), so a process lock covers them
#: all, and this process is the deadlines' only writer.
_LOCK = threading.RLock()

#: Makes each deadline compare-and-set (the in-memory comparison and the
#: store write) one step. Taken inside :data:`_LOCK` by the switch paths
#: after their Home Assistant command, and alone by the worker's clear when
#: the setting is 0, which sends no command and so needn't order against
#: one: a slow write there never holds a manual switch's command back.
_WRITE_LOCK = threading.RLock()

#: Guards the write generation below (taken briefly, never across I/O).
_GEN_LOCK = threading.Lock()
#: Bumped by every successful deadline write (:func:`_save`).
_gen = 0
#: ``(generation, deadlines)``: what the store holds as of that generation,
#: from the last successful write or a read no write overlapped.
_known = (0, None)


class DeadlinesUnknown(RuntimeError):
    """Under :data:`_LOCK`, the deadlines couldn't be told without a read."""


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


def _stored(seconds=STATE_READ_SECONDS):
    """The deadlines in the store, read within ``seconds`` in all (raises if not)."""
    raw = app_state(APP).get(AUTO_OFF_KEY, deadline=time.monotonic() + seconds) or {}
    return {eid: dt.datetime.fromisoformat(at) for eid, at in raw.items()}


def _snapshot(seconds=STATE_READ_SECONDS):
    """``(generation, deadlines)`` read now, outside :data:`_LOCK`; raises if the read fails."""
    global _known
    gen = _gen
    due = _stored(seconds)
    with _GEN_LOCK:
        if _gen == gen:
            _known = (gen, dict(due))
    return gen, due


def _current(snap):
    """Under :data:`_WRITE_LOCK`, without I/O: the deadlines now, given ``snap``
    (:func:`_snapshot`, read before the lock). If something was written since,
    the last write says what's stored. Raises :class:`DeadlinesUnknown` when
    the snapshot failed (None) or no write since it is known."""
    if snap is not None:
        gen, due = snap
        if gen == _gen:
            return dict(due)
    gen, known = _known
    if snap is not None and gen == _gen and known is not None:
        return dict(known)
    raise DeadlinesUnknown("the auto-off deadlines couldn't be read")


def _try_snapshot(seconds):
    try:
        return _snapshot(seconds)
    except Exception:  # noqa: BLE001 - the state store, whatever failed
        logger.warning("Couldn't read the auto-off deadlines within %.1f s", seconds, exc_info=True)
        return None


def pending():
    """entity_id -> aware datetime it goes off. Nothing is pending only when
    the settings store says the auto-off is 0 (an unanswered read shows the
    deadlines the worker would still enforce). Never writes: the worker clears
    deadlines left from before the setting went to 0 (:func:`enforce_auto_off`).
    Raises if the deadlines can't be read."""
    minutes, authoritative = current_minutes(SWITCH_READ_SECONDS)
    if authoritative and not minutes:
        return {}
    return _snapshot()[1]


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
    global _gen, _known
    if due:
        app_state(APP).set(AUTO_OFF_KEY, {eid: at.isoformat() for eid, at in due.items()})
    else:
        app_state(APP).delete(AUTO_OFF_KEY)
    with _GEN_LOCK:
        _gen += 1
        _known = (_gen, dict(due))


_READ = object()


def schedule_off(entity_id, now=None, minutes=None, snap=_READ):
    """Turn ``entity_id`` off after ``minutes`` (default: the setting); returns
    when, or None (no auto-off: only when the store said 0). The setting and
    the deadlines (``snap``) are read before the lock unless given."""
    if minutes is None:
        minutes = current_minutes()[0]
    if snap is _READ:
        snap = _try_snapshot(SWITCH_READ_SECONDS)
    with _LOCK:
        if not minutes:
            cancel_off(entity_id, snap=snap)
            return None
        at = _now(now) + dt.timedelta(minutes=minutes)
        with _WRITE_LOCK:
            due = _current(snap)
            due[entity_id] = at
            _save(due)
        return at


def cancel_off(entity_id, snap=_READ):
    """Clear ``entity_id``'s deadline, whatever the setting says (raises if the store fails)."""
    if snap is _READ:
        snap = _try_snapshot(SWITCH_READ_SECONDS)
    with _LOCK, _WRITE_LOCK:
        due = _current(snap)
        if due.pop(entity_id, None) is not None:
            _save(due)


def after_switch(entity_id, on, admin, minutes=None, snap=_READ):
    """The one auto-off rule, after ``entity_id`` was switched successfully.

    On, by anyone but an admin: (re)start its countdown. Off, or on by an
    admin: nothing pending. Returns the off time, or None. Devices without
    ``auto_off`` are left alone. Raises if the deadline can't be saved;
    callers switch through :func:`switch_timed`, which handles that.
    ``minutes`` and ``snap``: the setting and the deadlines, if already read."""
    if entity_id not in AUTO_OFF_IDS:
        return None
    if on and not admin:
        return schedule_off(entity_id, minutes=minutes, snap=snap)
    cancel_off(entity_id, snap=snap)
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
    # Read before the lock, each within its limit: only the switch and the
    # deadline's compare-and-set happen under it. A guest's ON without an
    # answer from the settings store is timed anyway (current_minutes).
    minutes = current_minutes()[0] if on and not admin else None
    snap = _try_snapshot(SWITCH_READ_SECONDS)
    with _LOCK:
        ok, err = send(on)
        if not ok:
            return False, err, None
        for attempt in (1, 2):
            try:
                return True, None, after_switch(entity_id, on, admin=admin, minutes=minutes, snap=snap)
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
    says, within :data:`SETTING_READ_SECONDS`, that the auto-off is 0; only
    then are the deadlines cleared, without turning anything off. A failed,
    slow or cold settings read still turns the heaters off on time, and so
    does a failed deadline read, from the last deadlines this process knew.

    Every read happens before :data:`_LOCK` is taken, so a guest's or admin's
    switch never waits behind one. Under the lock, per device, the deadline
    is compared in memory with the one read (:func:`_current`) before the OFF
    and cleared after it only if it's still that one, so a countdown
    restarted or cancelled meanwhile wins."""
    try:
        snap = _snapshot(STATE_READ_SECONDS)
    except Exception:  # noqa: BLE001 - the state store, whatever failed
        gen, known = _known
        if known is None:
            raise
        logger.warning("Couldn't read the auto-off deadlines; enforcing the last known ones", exc_info=True)
        snap = (gen, dict(known))
    due = snap[1]
    if not due:
        return []
    if read_minutes(SETTING_READ_SECONDS) == 0:
        cleared = []
        # Not under _LOCK: no command is sent, and a slow write here mustn't
        # hold back a guest's switch (it waits, if at all, only for its own
        # deadline write, after its command has gone to Home Assistant).
        with _WRITE_LOCK:
            current = _current(snap)
            for eid, at in due.items():
                if current.get(eid) == at:
                    current.pop(eid)
                    cleared.append(eid)
            if cleared:
                _save(current)
        if cleared:
            logger.info("Auto-off is off: cleared the pending deadlines (%s)", ", ".join(cleared))
        return []
    now = _now(now)
    done = []
    for eid, at in due.items():
        if at > now:
            continue
        with _LOCK:
            if _current(snap).get(eid) != at:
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
            with _WRITE_LOCK:
                current = _current(snap)
                if current.get(eid) == at:
                    current.pop(eid)
                    _save(current)
    return done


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
