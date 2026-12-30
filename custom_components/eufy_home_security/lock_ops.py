"""Who last operated a lock, from the lock's own push.

A lock or unlock push names the operation in ``event_type``. The library maps those
codes to locked or unlocked (``PUSH_STATES``). The operator's name is
``SecurityEvent.person_name`` when the library lifted one. On a lock push the eufy
payload often carries the user in ``nick_name``, which the library leaves unlifted
(it lifts ``nick_name`` only on an identified-person detection). The integration
does not parse that payload: until the library lifts the lock user, the sensor
falls back to the source.

The source labels for event types 257-269 are the lock push events the eufy
security client names. Other lock and unlock codes the library lists still count
as an operation; their source is unknown.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import Final

from eufy_home_security import LockState, SecurityEvent
from eufy_home_security.devices.locks import PUSH_STATES

# Lock and unlock event types the eufy security client names (LockPushEvent).
_SOURCES: Final = MappingProxyType(
    {
        257: "manual",
        258: "auto",
        259: "passcode",
        260: "fingerprint",
        261: "app",
        262: "manual",
        263: "keypad",
        264: "app",
        265: "auto",
        266: "passcode",
        267: "fingerprint",
        268: "temporary_passcode",
        269: "temporary_passcode",
    }
)

SOURCE_LABELS: Final = MappingProxyType(
    {
        "manual": "Manual",
        "auto": "Auto lock",
        "passcode": "Passcode",
        "fingerprint": "Fingerprint",
        "app": "App",
        "keypad": "Keypad",
        "temporary_passcode": "Temporary passcode",
    }
)

ACTION_LOCKED: Final = "locked"
ACTION_UNLOCKED: Final = "unlocked"


def is_lock_operation(event: SecurityEvent) -> bool:
    """Whether ``event`` is a lock or unlock push the library maps to a lock state."""
    if event.event_type is None:
        return False
    state = PUSH_STATES.get(event.event_type)
    return state in (LockState.LOCKED, LockState.UNLOCKED)


def lock_action(event: SecurityEvent) -> str | None:
    """``locked`` or ``unlocked`` for a lock operation; None otherwise."""
    if event.event_type is None:
        return None
    state = PUSH_STATES.get(event.event_type)
    if state is LockState.LOCKED:
        return ACTION_LOCKED
    if state is LockState.UNLOCKED:
        return ACTION_UNLOCKED
    return None


def lock_source(event: SecurityEvent) -> str | None:
    """The named source of a lock operation; None when the event type has no name."""
    if event.event_type is None:
        return None
    return _SOURCES.get(event.event_type)


def lock_user_name(event: SecurityEvent) -> str | None:
    """Who operated the lock: the library's lifted ``person_name``, if any."""
    return event.person_name


def person_name_state(event: SecurityEvent) -> str | None:
    """The Person name sensor's state: the user, else the source label."""
    name = lock_user_name(event)
    if name is not None:
        return name
    source = lock_source(event)
    if source is None:
        return None
    return SOURCE_LABELS[source]
