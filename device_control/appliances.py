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

The worker's safety net (:func:`_observe`) backs that up: every tick, an
auto-off device Home Assistant reports on, with the setting not 0 (the last
value known while the settings store is down, else the default), that has
no deadline in memory and no admin exemption from this process, gets one of
now + the setting. So heaters that are on are turned off within the setting
plus one tick of this process seeing them, even after a restart or with the
state store down (a deadline lost or never saved). A deadline stays until
Home Assistant reads its device off (its OFF is sent again every tick until
then), and a shorter setting brings the running ones in to now + the setting.
An admin's untimed ON is exempt for the life of the process only (a reading
of off ends it; unavailable or unknown doesn't).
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
#: command and the change to the deadlines in memory (:func:`_change`), so a
#: due OFF can't erase a fresh countdown or cut a new ON short, and commands
#: reach Home Assistant in the order the deadlines change. Nothing else
#: happens under it: the setting and the deadlines are read (each within a
#: time limit) before it's taken, and the deadlines are written to the store
#: after it's released (:func:`_flush`), so a switch never waits behind a
#: read or a write. One server process runs the routes and the worker
#: (worker.should_start), so a process lock covers them all, and this
#: process is the deadlines' only writer.
_LOCK = threading.RLock()

#: Orders the store writes (:func:`_flush`). Never taken with :data:`_LOCK`
#: held, and :data:`_LOCK` is never taken under it.
_WRITE_LOCK = threading.Lock()

#: Guards the state below (taken briefly, never across I/O).
_GEN_LOCK = threading.Lock()
#: Bumped by every change to the deadlines (under :data:`_LOCK`).
_gen = 0
#: ``(generation, deadlines)``: the deadlines as of that generation, from the
#: last change or from a read of the store that no change overlapped.
_known = (0, None)
#: The generation the store holds. Behind :data:`_gen` while a change is on
#: its way to the store, or after its write failed: this process knows
#: better than the store then, and :func:`_snapshot` answers from memory.
_stored_gen = 0
#: A store write is in flight (:func:`_flush`).
_writing = False
#: None while memory knows every deadline. Else the devices whose deadlines
#: memory knows better than the store: changes made without a read of the
#: store (it didn't answer). The store is read and merged before the next
#: write (:func:`_flush`) or answer (:func:`_snapshot`); a device in here
#: with no deadline in memory has had its deadline cleared.
_partial = None
#: Bumped (under :data:`_LOCK`) by every Home Assistant command to an
#: auto-off device, so a request's failure handling can tell that a newer
#: command has gone out since its own (:func:`switch_timed`).
_seq = 0
#: ``time.monotonic()`` of the last store write that failed, None if none
#: since the store was last seen to match memory. A write that timed out may
#: still land later, after a newer one: until the store is seen to match
#: memory for :data:`SUSPECT_SECONDS`, the saver (:func:`_save_pending`) reads
#: it back and rewrites it from memory when it differs.
_suspect = None
SUSPECT_SECONDS = 120
#: The saver thread (:func:`_save_in_background`), one at a time.
_saver = None
#: Devices an admin turned on (untimed) in this process: the safety net
#: (:func:`_observe`) leaves them alone until they read off (not
#: unavailable or unknown), are switched
#: off, or turned on by a guest. Memory only: a restart ends the exemption.
_exempt = set()
#: How long a worker tick waits for its saver before returning (a stuck
#: write never holds up the next check of the deadlines).
SAVE_WAIT_SECONDS = 1.0


class _Partial(dict):
    """Deadlines known for some devices only (see :data:`_partial`)."""


def _memory():
    """Under :data:`_LOCK`, without I/O: the deadlines memory holds now
    (:class:`_Partial` while it doesn't know them all)."""
    known = dict(_known[1] or {})
    return _Partial(known) if _partial is not None or _known[1] is None else known


def _merge(stored, known, partial):
    """The store's deadlines with memory's for the devices in ``partial``."""
    merged = {eid: at for eid, at in stored.items() if eid not in partial}
    merged.update({eid: at for eid, at in known.items() if eid in partial})
    return merged


def _next_seq():
    """Under :data:`_LOCK`: a Home Assistant command went out; its number."""
    global _seq
    with _GEN_LOCK:
        _seq += 1
        return _seq


class DeadlinesNotSaved(RuntimeError):
    """A change to the deadlines couldn't be written to the store."""


#: switch_timed error codes (:class:`TimerError`). A guest's ON whose deadline
#: couldn't be saved: off again.
NO_TIMER = "no_timer"
#: ... and turning it off again failed too: on, its deadline kept in memory only.
NO_TIMER_STILL_ON = "no_timer_still_on"
#: An admin's ON whose old (guest) deadline couldn't be cleared.
OLD_TIMER_KEPT = "old_timer_kept"
#: Codes after which the device is on.
STILL_ON = frozenset({NO_TIMER_STILL_ON, OLD_TIMER_KEPT})
TIMER_ERRORS = STILL_ON | {NO_TIMER}


def plural(entity_id):
    """Whether the device's name is plural ("Deck Heaters")."""
    name = next((d["name"] for ds in GROUPS.values() for d in ds if d["entity_id"] == entity_id), "")
    last = name.split()[-1].casefold() if name else "s"
    return last.endswith("s") and not last.endswith("ss")


def timer_message(code, entity_id=None, at=None):
    """What the tile and the plan say (after "Deck Heaters: ") for an error
    ``code``; ``at``: the off time still pending in memory, if known."""
    many = plural(entity_id) if entity_id else True
    if code == NO_TIMER:
        return "Couldn't start the auto-off timer, so they're off again. Try again in a minute."
    if code == OLD_TIMER_KEPT:
        return ("They're on, but an earlier auto-off timer couldn't be cleared, "
                "so they may still turn off on it. Try again in a minute.")
    they_are, them = ("They're", "them") if many else ("It's", "it")
    when = f"at {clock(at)}" if at is not None else ("on their own" if many else "on its own")
    return (f"{they_are} on and should still turn off {when}, but the auto-off timer couldn't be saved. "
            f"To be sure, please turn {them} off when you're done.")


class TimerError(str):
    """A :func:`switch_timed` error: the message the tile and plan show, with
    its ``code`` (match on that, never the text) and ``at``, the off time
    still pending in memory (:data:`NO_TIMER_STILL_ON`), or None."""

    def __new__(cls, code, entity_id=None, at=None):
        self = super().__new__(cls, timer_message(code, entity_id, at))
        self.code, self.at = code, at
        return self


def timer_code(error):
    """``error``'s :class:`TimerError` code, or None (any other error)."""
    return getattr(error, "code", None)


def _stored(seconds=STATE_READ_SECONDS):
    """The deadlines in the store, read within ``seconds`` in all (raises if not)."""
    raw = app_state(APP).get(AUTO_OFF_KEY, deadline=time.monotonic() + seconds) or {}
    return {eid: dt.datetime.fromisoformat(at) for eid, at in raw.items()}


def _snapshot(seconds=STATE_READ_SECONDS):
    """``(generation, deadlines)`` now, outside :data:`_LOCK`. From memory once
    it knows them all: this process is the deadlines' only writer, so the
    store can only lag memory, or hold a write that timed out and landed late
    (older than memory); it's never read over memory then. Else read from the
    store within ``seconds`` (raises if that read fails) and merged with what
    memory knows."""
    global _known
    with _GEN_LOCK:
        gen, known, partial = _gen, _known[1], _partial
    if known is not None and partial is None:
        return gen, dict(known)
    due = _stored(seconds)
    if partial is not None:
        return gen, _merge(due, known or {}, partial)
    with _GEN_LOCK:
        if _gen == gen and _stored_gen == gen:
            _known = (gen, dict(due))
    return gen, due


def _current(snap):
    """Under :data:`_LOCK`, without I/O: the deadlines now, given ``snap``
    (:func:`_snapshot`, read before the lock). If they changed since, memory
    says what they are. When the snapshot failed (None), what memory knows,
    as :class:`_Partial`: a change made from it is merged with the store
    before it's written (:func:`_flush`), so the store's other deadlines
    are kept and a switch is never left without its own."""
    if snap is not None:
        gen, due = snap
        if gen == _gen:
            return dict(due)
        if _partial is None and _known[1] is not None:
            return dict(_known[1])
    return _Partial(_known[1] or {})


def _try_snapshot(seconds):
    try:
        return _snapshot(seconds)
    except Exception:  # noqa: BLE001 - the state store, whatever failed
        logger.warning("Couldn't read the auto-off deadlines within %.1f s", seconds, exc_info=True)
        return None


class _Change:
    """A change to the deadlines in memory: its generation, the deadlines it
    replaced, and the store's generation if the store held those."""

    def __init__(self, gen, base, base_stored, partial=None, known=None):
        self.gen, self.base, self.base_stored, self.partial = gen, base, base_stored, partial
        #: What memory held before (None: nothing known, a fresh process).
        self.known = known


def _change(base, due, cleared=()):
    """Under :data:`_LOCK`, without I/O: the deadlines go from ``base``
    (:func:`_current`) to ``due``. Returns the change for :func:`_flush`, or
    None if nothing changed. ``cleared``: devices whose deadline is cleared
    even if memory doesn't know one (``base`` is :class:`_Partial`): a
    tombstone, so the store's (unread) deadline is deleted when it's next
    written and never comes back."""
    global _gen, _known, _partial
    with _GEN_LOCK:
        before, held = _partial, _known[1]
        if isinstance(base, _Partial):
            changed = {eid for eid in set(base) | set(due) if base.get(eid) != due.get(eid)}
            changed |= {eid for eid in cleared if eid not in due and eid not in (_partial or ())}
            if not changed:
                return None
            _partial = frozenset((_partial or frozenset()) | changed)
            base_stored = None
        else:
            if due == base:
                return None
            _partial = None
            base_stored = _stored_gen if _stored_gen == _gen else None
        _gen += 1
        _known = (_gen, dict(due))
        return _Change(_gen, base, base_stored, before, held)


def _revert(change):
    """Under :data:`_LOCK`, without I/O: undo ``change``, whose write failed,
    if nothing has changed since (True). Back to what the store holds, the
    store counts as up to date again; otherwise the next write takes it there."""
    global _gen, _known, _stored_gen, _partial
    with _GEN_LOCK:
        if change is None or _gen != change.gen:
            return False
        if isinstance(change.base, _Partial):
            if _writing:
                return False  # its write is in flight: memory stays with it
            # Made without a read of the store: back to exactly what memory
            # knew, unknown included, so the store's deadlines stand (a
            # failed admin clear never turns an unread timer into none).
            _gen += 1
            _known = (_gen, None if change.known is None else dict(change.known))
            _partial = change.partial
            if _known[1] is None or _stored_gen == change.gen - 1:
                _stored_gen = _gen  # nothing of this process's to write
            return True
        _gen += 1
        _known = (_gen, dict(change.base))
        _partial = change.partial
        if change.base_stored is not None and _stored_gen == change.base_stored and not _writing:
            _stored_gen = _gen
        return True


def _save(due):
    """Write ``due`` to the store (:func:`_flush` only; never under :data:`_LOCK`)."""
    if due:
        app_state(APP).set(AUTO_OFF_KEY, {eid: at.isoformat() for eid, at in due.items()})
    else:
        app_state(APP).delete(AUTO_OFF_KEY)


def _flush(gen, tries=2):
    """Outside :data:`_LOCK`: bring the store to generation ``gen`` or later;
    True once it's there. Writes are ordered (:data:`_WRITE_LOCK`) and each
    writes the newest deadlines, so a late write never puts older deadlines
    over newer ones, and a write a later change already made isn't redone."""
    global _stored_gen, _writing, _known, _partial, _suspect
    for attempt in range(1, tries + 1):
        with _WRITE_LOCK:
            with _GEN_LOCK:
                if _stored_gen >= gen:
                    return True
                latest, due = _known
                partial = _partial
                if due is None and partial is None:
                    # Memory knows nothing (a fresh process, or a change
                    # undone back to that): the store stays as it is.
                    _stored_gen = max(_stored_gen, latest)
                    return True
                _writing = True
            try:
                if partial is not None:
                    # Made without a read: the store's other deadlines stay.
                    due = _merge(_stored(), due or {}, partial)
                _save(due)
                ok = True
            except Exception:  # noqa: BLE001 - the state store, whatever failed
                logger.warning("Couldn't save the auto-off deadlines (try %d)", attempt, exc_info=True)
                ok = False
            with _GEN_LOCK:
                _writing = False
                if not ok:
                    _suspect = time.monotonic()
                if ok:
                    _stored_gen = max(_stored_gen, latest)
                    if partial is not None and _gen == latest and _partial is partial:
                        _known, _partial = (latest, dict(due)), None
        if ok:
            return True
    return False


def _flush_unwritten():
    """The saver's catch-up: write a change whose write failed (or whose
    revert couldn't be marked written) once the store answers again."""
    with _GEN_LOCK:
        gen = _gen if _stored_gen != _gen else None
    if gen is not None and not _flush(gen, tries=1):
        logger.warning("The auto-off deadlines still aren't saved; retrying next time")


def _verify():
    """After a failed write (:data:`_suspect`), which may have landed late
    over a newer one: read the store back and rewrite it from memory if it
    differs, so a restart doesn't bring back an old deadline or lose a new
    one. Memory itself never takes the store's word (:func:`_snapshot`)."""
    global _suspect
    with _GEN_LOCK:
        since = _suspect
        if since is None or _partial is not None or _known[1] is None or _stored_gen != _gen:
            return
    with _WRITE_LOCK:
        with _GEN_LOCK:
            gen, due = _known
            if due is None or _gen != gen or _partial is not None or _stored_gen != gen:
                return  # nothing known, or a newer change; its write comes next
        try:
            stored = _stored()
            if stored == due:
                if time.monotonic() - since >= SUSPECT_SECONDS:
                    with _GEN_LOCK:
                        if _suspect == since:
                            _suspect = None
                return
            logger.warning("The stored auto-off deadlines differ from this process's; rewriting them")
            _save(due)
        except Exception:  # noqa: BLE001 - the state store, whatever failed
            logger.warning("Couldn't check the stored auto-off deadlines", exc_info=True)
            with _GEN_LOCK:
                _suspect = time.monotonic()


def _save_pending():
    _flush_unwritten()
    _verify()


def _save_in_background():
    """Start the saver (:func:`_save_pending`) unless it's running; returns its
    thread. It runs apart from the worker, so a slow or retried write never
    holds up a due OFF."""
    global _saver
    with _GEN_LOCK:
        if _saver is not None and _saver.is_alive():
            return _saver
        _saver = threading.Thread(target=_save_pending, name="device-control-saver", daemon=True)
        _saver.start()
        return _saver


def _reset():
    """Forget the deadlines this process knows (tests: each has its own store)."""
    global _gen, _known, _stored_gen, _writing, _partial, _seq, _last_minutes, _suspect, _saver, _late
    with _GEN_LOCK:
        saver = _saver
    if saver is not None:
        saver.join(10)
    with _GEN_LOCK:
        _gen, _known, _stored_gen, _writing, _partial, _seq = 0, (0, None), 0, False, None, 0
        _suspect, _saver, _late = None, None, None
        _exempt.clear()
    _last_minutes = None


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


_READ = object()
#: Per thread: inside :func:`switch_timed`, the changes it writes once it has
#: released the lock (None elsewhere: written straight away).
_local = threading.local()


def _commit(change):
    """Write ``change`` after the lock, or leave it to :func:`switch_timed`.
    Raises :class:`DeadlinesNotSaved` if the write fails (undone in memory
    when nothing has changed since)."""
    if change is None:
        return
    later = getattr(_local, "changes", None)
    if later is not None:
        later.append(change)
        return
    if not _flush(change.gen):
        with _LOCK:
            _revert(change)
        raise DeadlinesNotSaved("the auto-off deadlines couldn't be saved")


def schedule_off(entity_id, now=None, minutes=None, snap=_READ):
    """Turn ``entity_id`` off after ``minutes`` (default: the setting); returns
    when, or None (no auto-off: only when the store said 0). The setting and
    the deadlines (``snap``) are read before the lock unless given; the
    deadlines are written after it."""
    if minutes is None:
        minutes = current_minutes()[0]
    if snap is _READ:
        snap = _try_snapshot(SWITCH_READ_SECONDS)
    if not minutes:
        cancel_off(entity_id, snap=snap)
        return None
    with _LOCK:
        at = _now(now) + dt.timedelta(minutes=minutes)
        due = _current(snap)
        change = _change(due, {**due, entity_id: at})
    _commit(change)
    return at


def cancel_off(entity_id, snap=_READ):
    """Clear ``entity_id``'s deadline, whatever the setting says (raises if the store fails)."""
    if snap is _READ:
        snap = _try_snapshot(SWITCH_READ_SECONDS)
    with _LOCK:
        due = _current(snap)
        change = _change(due, {eid: at for eid, at in due.items() if eid != entity_id}, cleared=(entity_id,))
    _commit(change)


def after_switch(entity_id, on, admin, minutes=None, snap=_READ):
    """The one auto-off rule, after ``entity_id`` was switched successfully.

    On, by anyone but an admin: (re)start its countdown. Off: nothing
    pending. Returns the off time, or None. Devices without ``auto_off`` are
    left alone. Raises if the deadline can't be saved; callers switch
    through :func:`switch_timed`, which handles that. ``minutes`` and
    ``snap``: the setting and the deadlines, if already read.

    On by an admin: nothing here. Its clear of an old deadline is made by
    :func:`switch_timed` after the lock, in the store first and in memory
    only once that write is confirmed (:func:`_admin_clear`), so an admin
    ON whose clear fails leaves nothing behind."""
    if entity_id not in AUTO_OFF_IDS:
        return None
    if on and not admin:
        return schedule_off(entity_id, minutes=minutes, snap=snap)
    if not on:
        cancel_off(entity_id, snap=snap)
    return None


def _admin_clear(entity_id, seq, tries=2):
    """Outside :data:`_LOCK`: an admin's ON (command number ``seq``) went
    through; clear ``entity_id``'s old deadline. The deadlines are read from
    the store if memory doesn't know them all, written without it, and only
    then is memory changed, if nothing changed it since. Nothing is left
    behind otherwise: no tombstone, no change for the saver. Returns True
    once it's cleared (or there was none), False if not (the old deadline
    stands), None if a newer command went out first (its outcome stands)."""
    global _gen, _known, _partial, _stored_gen, _suspect
    for attempt in range(1, tries + 1):
        wrote = False
        with _WRITE_LOCK:
            with _GEN_LOCK:
                if _seq != seq:
                    return None
                gen, known, partial, in_sync = _gen, _known[1], _partial, _stored_gen == _gen
            try:
                if known is None or partial is not None:
                    stored = _stored()
                    base = stored if known is None else _merge(stored, known, partial)
                else:
                    base = dict(known)
                due = {eid: at for eid, at in base.items() if eid != entity_id}
                if due != base or not in_sync:
                    _save(due)
                    wrote = True
            except Exception:  # noqa: BLE001 - the state store, whatever failed
                logger.warning("Couldn't clear the auto-off of %s (try %d)", entity_id, attempt, exc_info=True)
                with _GEN_LOCK:
                    _suspect = time.monotonic()  # a timed-out write may still land
                continue
        with _LOCK:  # memory follows the confirmed write, if it's still current
            with _GEN_LOCK:
                if _gen == gen and _seq == seq:
                    _gen += 1
                    _known, _partial = (_gen, due), None
                    if wrote or in_sync:
                        _stored_gen = _gen
                    return True
                if wrote:
                    # Memory changed meanwhile: the store is rewritten from it
                    # (the saver; a newer request's own write).
                    _stored_gen = min(_stored_gen, _gen - 1)
                    _suspect = time.monotonic()
    return False


def _merged(changes):
    """``changes`` (one after another, nothing between) as one change, or None."""
    if not changes or changes[-1].gen - changes[0].gen != len(changes) - 1:
        return None
    first = changes[0]
    return _Change(changes[-1].gen, first.base, first.base_stored, first.partial, first.known)


def _drop(entity_id, at):
    """Under :data:`_LOCK`, without I/O: remove ``entity_id``'s deadline if it
    is still ``at``. Returns the change to write, if any."""
    known = _memory()
    if known.get(entity_id) != at:
        return None
    return _change(known, {eid: when for eid, when in known.items() if eid != entity_id})


def _hold(entity_id, minutes, snap):
    """Under :data:`_LOCK`, without I/O: a guest's ON failed or timed out, but
    may have reached Home Assistant. Heaters that may be on always have a
    deadline: (re)start it in memory; the saver writes it. If they're off, the
    worker's OFF then is harmless."""
    if not minutes:
        return
    due = _current(snap)
    _change(due, {**due, entity_id: _now() + dt.timedelta(minutes=minutes)})
    _local.held = True
    logger.warning("%s may be on after a failed ON; its auto-off runs anyway", entity_id)


def switch_timed(entity_id, on, admin, send, undo=None):
    """Switch ``entity_id`` and apply :func:`after_switch` as one step.

    ``send(turn_on)`` sends the Home Assistant command and returns
    ``(ok, error)`` (it may raise ``HA_ERRORS``); ``undo()`` turns it off
    again after a failed ON (default ``send(False)``; give it its own time
    budget). Returns ``(ok, error, at)``, ``at`` the off time or None (with
    :data:`NO_TIMER_STILL_ON`, the one still pending in memory). For an
    auto-off device the command and the change to the deadlines in memory
    happen under the lock the worker holds, so the two can't interleave; the
    deadlines are written to the store after it (tried twice), so the next
    switch never waits for this one's write. If that write fails, and no
    newer command has gone out and no later write has saved it meanwhile:

    - a guest's ON is turned off again: :data:`NO_TIMER`. If that fails too
      it is on, and keeps its deadline in memory (one is made if the
      deadlines couldn't even be read): :data:`NO_TIMER_STILL_ON`. The
      worker turns it off on time and retries the write every tick;
    - an admin's ON is on but may still go off on an old deadline:
      :data:`OLD_TIMER_KEPT`. Its clear is written before memory changes
      (:func:`_admin_clear`), so a failed one leaves nothing behind;
    - an OFF is done, and its deadline stays cleared in memory: the worker
      retries the write; it never comes back.

    After a newer command, this request undoes and reverts nothing: that
    command's outcome stands.
    """
    if entity_id not in AUTO_OFF_IDS:
        ok, err = send(on)
        return ok, err, None
    # Read before the lock, each within its limit. A guest's ON without an
    # answer from the settings store is timed anyway (current_minutes).
    minutes = current_minutes()[0] if on and not admin else None
    snap = _try_snapshot(SWITCH_READ_SECONDS)
    timed = on and not admin
    _local.changes = changes = []
    _local.held = False
    try:
        with _LOCK:
            try:
                ok, err = send(on)
            except BaseException:
                _next_seq()
                if timed:
                    _hold(entity_id, minutes, snap)
                raise
            seq = _next_seq()
            if not ok:
                if timed:
                    _hold(entity_id, minutes, snap)
                return False, err, None
            with _GEN_LOCK:  # the safety net's exemption: an admin's ON, until switched again
                if on and admin:
                    _exempt.add(entity_id)
                else:
                    _exempt.discard(entity_id)
            if on and admin:
                at, known = None, True  # cleared after the lock (_admin_clear)
            else:
                try:
                    at, known = after_switch(entity_id, on, admin=admin, minutes=minutes, snap=snap), True
                except Exception:  # noqa: BLE001 - the deadlines, whatever failed
                    logger.warning("Couldn't update the auto-off of %s", entity_id, exc_info=True)
                    at, known = None, False
            gen = _gen  # what the store must hold, even if this changed nothing
    finally:
        _local.changes = None
        if _local.held:  # written by the saver: this reply doesn't wait on the store
            _local.held = False
            _save_in_background()
    # The lock is released: written now, a slow store holds up only this reply.
    if on and admin:
        cleared = _admin_clear(entity_id, seq)
        if cleared:
            return True, None, None
        if cleared is False:
            logger.error("%s is on, but its old auto-off couldn't be cleared", entity_id)
        return False, TimerError(OLD_TIMER_KEPT, entity_id), None
    if known and _flush(gen):
        return True, None, at
    change = _merged(changes)
    with _LOCK:
        with _GEN_LOCK:
            saved, newer = _stored_gen >= gen, _seq != seq
        mine = _memory().get(entity_id)
        if saved:
            # A write since (the worker's, or a newer request's) saved it.
            return True, None, mine if timed else None
        if not on:
            # Off, and cleared in memory for good; the worker writes it.
            logger.warning("%s is off; its cleared auto-off is saved later", entity_id)
            return True, None, None
        if newer:
            # A newer command went out since: its outcome stands. Nothing of
            # this one is undone or reverted.
            if mine is None:
                return True, None, None
            return False, TimerError(NO_TIMER_STILL_ON, entity_id, mine), mine
        logger.error("No auto-off saved for %s; turning it off again", entity_id)
        try:
            back, back_err = (undo or (lambda: send(False)))()
        except HA_ERRORS as exc:
            back, back_err = False, exc
        dropped, kept = None, None
        if back:
            if not _revert(change) and at is not None:
                dropped = _drop(entity_id, at)
        else:
            kept = _memory().get(entity_id)
            if kept is None and minutes:
                # Fail safe: it's on, so it gets a deadline in memory even
                # with nothing known of the store's.
                base = _memory()
                kept = _now() + dt.timedelta(minutes=minutes)
                _change(base, {**base, entity_id: kept})
    if dropped is not None:
        _flush(dropped.gen, tries=1)
    if not back:
        # Fail safe: it's on, so its deadline stays in memory. The worker
        # still turns it off on time and retries the write every tick
        # (_flush_unwritten); only a restart before then loses it.
        logger.error("Couldn't turn %s off again (%s): it is on with its auto-off unsaved",
                     entity_id, back_err)
        return False, TimerError(NO_TIMER_STILL_ON, entity_id, kept), kept
    return False, TimerError(NO_TIMER, entity_id), None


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

    Every read happens before :data:`_LOCK` is taken and every write after
    it's released, so a guest's or admin's switch never waits behind one.
    Under the lock, per device, the deadline is compared in memory with the
    one read (:func:`_current`) before the OFF, so a countdown restarted or
    cancelled meanwhile wins. A deadline is cleared only once Home Assistant
    reads the device off (:func:`_observe`, after every due OFF, waited on
    for :data:`HA_READ_SECONDS` at most; a slower read is used the next
    tick); until then its OFF is sent again every tick.
    Ticks start every ``worker.TICK`` seconds however long one takes.
    A due OFF never waits on a write: unsaved changes are written by the
    saver thread (:func:`_save_in_background`), which a tick waits on for
    :data:`SAVE_WAIT_SECONDS` at most, so the next tick comes on time even
    while a write is stuck or retried."""
    try:
        return _enforce(now)
    finally:
        _save_in_background().join(SAVE_WAIT_SECONDS)


def _enforce(now):
    try:
        snap = _snapshot(STATE_READ_SECONDS)
        due = snap[1]
    except Exception:  # noqa: BLE001 - the state store, whatever failed
        # Enforce what memory knows (nothing, in a fresh process); the
        # safety net still times heaters that are on.
        logger.warning("Couldn't read the auto-off deadlines; enforcing the last known ones", exc_info=True)
        snap, due = None, dict(_known[1] or {})
    minutes = read_minutes(SETTING_READ_SECONDS)
    # Last tick's HA read, if it finished after that tick stopped waiting
    # (taken every tick, so one is never left behind; no I/O).
    late = _take_late()
    if minutes == 0:
        if due:
            with _LOCK:  # in memory only: no command, no I/O
                current = _current(snap)
                cleared = [eid for eid, at in due.items() if current.get(eid) == at]
                change = _change(current, {eid: at for eid, at in current.items() if eid not in cleared})
            if change is not None:
                # Cleared in memory for good; the saver writes it (and retries).
                logger.info("Auto-off is off: cleared the pending deadlines (%s)", ", ".join(cleared))
        return []
    now = _now(now)
    net = _net_minutes(minutes)
    if late is not None:
        # In memory only, so it holds no OFF up; before the OFFs, so this
        # tick's own OFFs don't count as a switch made since it was read.
        _apply(net, snap, *late)
    done = []
    # The due OFFs first: nothing below (the cap, Home Assistant's states)
    # ever holds one up. A deadline stays (in memory and the store) after its
    # OFF until Home Assistant reports the device off (_observe), so a device
    # still on is sent OFF again every tick, never given a fresh countdown.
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
            _next_seq()
            if not ok:
                logger.warning("Auto-off of %s failed (%s); will retry", eid, err)
                continue
            logger.info("Auto-off: turned %s off", eid)
            done.append(eid)
            with _GEN_LOCK:
                _exempt.discard(eid)
    if net:
        _cap(net, snap, now)
    _observe(net, snap, now)
    return done


def _net_minutes(fresh):
    """The setting the safety net uses: ``fresh`` (this tick's read) if it
    answered; else the last value the settings store gave this process (0:
    auto-off disabled, no net); else, never read since startup, the default.
    So the net still runs while the settings store is down."""
    if fresh is not None:
        return fresh
    return DEFAULT_AUTO_OFF_MINUTES if _last_minutes is None else _last_minutes


def _cap(minutes, snap, now):
    """No auto-off device's deadline is later than now + ``minutes`` (the setting the net uses,
    :func:`_net_minutes`): a shorter setting bounds the countdowns already
    running, on the first tick it's known (after a restart too). Only ever
    brings a deadline in, so it doesn't creep: a capped one is then within
    the limit. In memory only (the saver writes it)."""
    limit = now + dt.timedelta(minutes=minutes)
    with _LOCK:
        current = _current(snap)
        capped = [eid for eid, at in current.items() if eid in AUTO_OFF_IDS and at > limit]
        if not capped:
            return []
        _change(current, {**current, **{eid: limit for eid in capped}})
    logger.warning("Auto-off is now %s min: %s brought in to %s", minutes, ", ".join(capped), clock(limit))
    return capped


#: How long, in seconds, a worker tick waits for its read of the auto-off
#: devices' states (after the due OFFs). A read that takes longer isn't lost:
#: the next tick uses it (:func:`_take_late`).
HA_READ_SECONDS = 3.0
#: The read the last tick stopped waiting for: (thread, box, seq, at), where
#: ``box`` gets its result, ``seq`` is the command count when it started and
#: ``at`` the tick's time. Cleared when the next tick takes it.
_late = None


def _start_read(ids, now, seconds=None):
    """Read Home Assistant's states for ``ids``, waiting ``seconds`` at most
    (default :data:`HA_READ_SECONDS`, looked up at call time). Returns
    ``(seen, seq, at)``, or None if it failed or is still running. A read
    still running is kept in :data:`_late` for the next tick, and no other
    starts while it runs. The SDK's batch read has no deadline of its own,
    so it runs in a thread."""
    global _late
    seconds = HA_READ_SECONDS if seconds is None else seconds
    with _GEN_LOCK:
        if _late is not None:
            logger.warning("The last read of the auto-off devices' states is still waiting; skipped")
            return None
        seq = _seq
    box = {}

    def read():
        try:
            box["seen"] = get_entity_states(ids) or {}
        except Exception as exc:  # noqa: BLE001 - HA or the hub, whatever failed
            box["error"] = exc
    thread = threading.Thread(target=read, name="device-control-ha-read", daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        with _GEN_LOCK:
            _late = (thread, box, seq, now)
        logger.warning("The auto-off devices' states took over %.1f s; the next tick uses them", seconds)
        return None
    if "error" in box:
        logger.warning("Couldn't read the auto-off devices' states (%s)", box["error"])
        return None
    return box["seen"], seq, now


def _take_late():
    """The read the last tick stopped waiting for, if it has finished
    (``(seen, seq, at)``, or None if it failed). No waiting, no I/O. A read
    still running stays in :data:`_late`."""
    global _late
    with _GEN_LOCK:
        if _late is None or _late[0].is_alive():
            return None
        _thread, box, seq, at = _late
        _late = None
    if "seen" not in box:
        logger.warning("Couldn't read the auto-off devices' states (%s)", box.get("error"))
        return None
    logger.info("Auto-off: using the devices' states read late (from %s)", clock(at))
    return box["seen"], seq, at


def _is_off(state):
    """Home Assistant says it's off: "off", not unavailable, unknown or missing."""
    return bool(state) and state.get("state") == "off"


def _observe(minutes, snap, now):
    """After the due OFFs (so it never holds one up), read Home Assistant's
    states (:func:`_start_read`) and act on them (:func:`_apply`)."""
    got = _start_read(sorted(AUTO_OFF_IDS), now)
    return [] if got is None else _apply(minutes, snap, *got)


def _apply(minutes, snap, seen, seq, at):
    """Act on Home Assistant's states ``seen``, read from ``at`` (the time of
    the tick that started the read):

    - a deadline due by ``at`` whose device reads off is done: cleared (the
      OFF took); one that still reads on (or can't be read) stays, and is
      sent OFF again next tick;
    - the safety net, when ``minutes`` isn't 0: every auto-off device that
      reads on with no deadline in memory and no admin exemption from this
      process gets one, ``at`` + ``minutes`` (:func:`_net_minutes`);
    - only a device that reads off loses its exemption (not unavailable or
      unknown: an admin's ON may still be on).

    In memory, written by the saver (best effort). Skipped if any command
    went out after the read started (``seq``): the next read looks again."""
    ids = sorted(AUTO_OFF_IDS)
    on = [eid for eid in ids if is_on(seen.get(eid))]
    off = [eid for eid in ids if _is_off(seen.get(eid))]
    with _LOCK:
        with _GEN_LOCK:
            if _seq != seq:
                return []  # switched meanwhile: what was read may be out of date
            _exempt.difference_update(off)
            exempt = set(_exempt)
        current = _current(snap)
        done = [eid for eid in off if eid in current and current[eid] <= at]
        timed = [] if not minutes else [eid for eid in on if current.get(eid) is None and eid not in exempt]
        if not done and not timed:
            return []
        deadline = at + dt.timedelta(minutes=minutes or 0)
        _change(current, {**{e: a for e, a in current.items() if e not in done}, **{eid: deadline for eid in timed}})
    if done:
        logger.info("Auto-off: %s seen off; deadline cleared", ", ".join(done))
    if timed:
        logger.warning("Safety net: %s on with no auto-off; turning off at %s", ", ".join(timed), clock(deadline))
    return timed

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
