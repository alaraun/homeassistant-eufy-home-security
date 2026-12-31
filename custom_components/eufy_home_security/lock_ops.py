"""Who last operated a lock, from the lock's own push.

A lock or unlock push is one the library names a method for and maps to locked or
unlocked. The method is ``SecurityEvent.lock_method``. The operator's name is
``SecurityEvent.person_name`` when the library lifted one. The integration holds no
eufy event codes: it reads those library fields only.
"""

from __future__ import annotations

from typing import Final

from eufy_home_security import LockMethod, LockState, SecurityEvent
from eufy_home_security.devices.locks import PUSH_STATES

ACTION_LOCKED: Final = "locked"
ACTION_UNLOCKED: Final = "unlocked"

# Fault and offline pushes name a method, and are no lock or unlock.
_NOT_AN_OPERATION: Final = frozenset({LockMethod.JAMMED, LockMethod.OFFLINE})


def is_lock_operation(event: SecurityEvent) -> bool:
    """Whether ``event`` is a lock or unlock push the library maps to a lock state."""
    method = event.lock_method
    if method is None or method in _NOT_AN_OPERATION or event.event_type is None:
        return False
    return PUSH_STATES.get(event.event_type) in (LockState.LOCKED, LockState.UNLOCKED)


def lock_action(event: SecurityEvent) -> str | None:
    """``locked`` or ``unlocked`` for a lock operation; None otherwise."""
    if not is_lock_operation(event) or event.event_type is None:
        return None
    state = PUSH_STATES.get(event.event_type)
    if state is LockState.LOCKED:
        return ACTION_LOCKED
    if state is LockState.UNLOCKED:
        return ACTION_UNLOCKED
    return None


def lock_source(event: SecurityEvent) -> str | None:
    """The library's method of a lock operation; None when the push names none."""
    if not is_lock_operation(event) or event.lock_method is None:
        return None
    return event.lock_method.value


def lock_user_name(event: SecurityEvent) -> str | None:
    """Who operated the lock: the library's lifted ``person_name``, if any."""
    return event.person_name


def changed_by(event: SecurityEvent) -> str | None:
    """The lock's ``changed_by``: the user name, else the method."""
    name = lock_user_name(event)
    if name:
        return name
    return lock_source(event)
