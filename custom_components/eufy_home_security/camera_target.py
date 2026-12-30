"""Resolve a registered camera to its loaded account and station, and check a user's
permission on it."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from homeassistant.auth.models import User
from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import entity_registry as er

from eufy_home_security import entity_unique_id

from . import detections
from .const import CAMERA_KEY, DOMAIN

if TYPE_CHECKING:
    from eufy_home_security import Station

    from .runtime import EufyConfigEntry

ERR_NOT_FOUND: Final = "not_found"
ERR_UNAVAILABLE: Final = "unavailable"


class CameraTargetError(Exception):
    """A camera request refused with a WebSocket error code and message."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def check_entity_access(user: User, entity_id: str, permission: str) -> None:
    """Raise ``Unauthorized`` unless ``user`` has ``permission`` on ``entity_id``.

    Call it before any lookup: the answer then tells nothing about the entity. The
    websocket API answers it ``unauthorized``.
    """
    if not user.permissions.check_entity(entity_id, permission):
        raise Unauthorized(user_id=user.id, entity_id=entity_id, permission=permission)


def get_camera_target(hass: HomeAssistant, entity_id: str) -> tuple[EufyConfigEntry, Station, str]:
    """Return the loaded entry, station and serial for an eufy camera entity."""
    registered = er.async_get(hass).async_get(entity_id)
    if (
        registered is None
        or registered.platform != DOMAIN
        or registered.domain != CAMERA_DOMAIN
        or registered.config_entry_id is None
    ):
        raise CameraTargetError(ERR_NOT_FOUND, "Not a camera of this integration")
    entry: EufyConfigEntry | None = hass.config_entries.async_get_entry(registered.config_entry_id)
    if entry is None or entry.state is not ConfigEntryState.LOADED:
        raise CameraTargetError(ERR_UNAVAILABLE, "The camera's account is not loaded")
    for coordinator in entry.runtime_data.coordinators.values():
        for device_sn in detections.paired_device_kinds(coordinator.station):
            if entity_unique_id(device_sn, CAMERA_KEY) == registered.unique_id:
                return entry, coordinator.station, device_sn
    raise CameraTargetError(ERR_NOT_FOUND, "Not a camera of this integration")
