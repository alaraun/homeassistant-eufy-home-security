"""Device grades follow the device's product code, not only its serial.

The cloud lists a product code per device (``device_new_pn``, ``CloudDevice.product_code``),
the code the library reads the device's settings, lock and garage data by. The
integration grades a device the same way: it passes that code to
``profile_for_serial`` wherever it decides on a lock, garage doors or a ring.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final

import pytest
from conftest import detection_event, now_ms, set_up_warm, wait_until
from eufy_home_security import DetectionType, EufySecurity
from eufy_home_security.devices import DeviceProfile, profile_for_serial
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation
from homeassistant.core import HomeAssistant

from custom_components.eufy_home_security import detections

_CAMERA: Final = SYNTHETIC.camera_sn
_LOCK_SN: Final = "T8510P0000000001"
# A product code other than the one the camera's serial names, with the same grades.
_CAMERA_CODE: Final = "T8160C"
_LOCK_CODE: Final = "T85D0"
_GARAGE_CODE: Final = "T8452"

type _Calls = list[tuple[str, str | None]]


@pytest.fixture
def graded(monkeypatch: pytest.MonkeyPatch) -> _Calls:
    """Every ``(serial, product_code)`` the integration grades, the library answering."""
    calls: _Calls = []

    def recording(serial: str, product_code: str | None = None) -> DeviceProfile | None:
        calls.append((serial, product_code))
        return profile_for_serial(serial, product_code)

    monkeypatch.setattr(detections, "profile_for_serial", recording)
    return calls


def test_each_grade_passes_the_product_code(graded: _Calls) -> None:
    """The lock, garage and ring checks and the press routing grade by the given code."""
    press = detection_event(DetectionType.DOORBELL_PRESS, t_ms=now_ms())
    detections.has_lock(_CAMERA, _LOCK_CODE)
    detections.has_garage_doors(_CAMERA, _GARAGE_CODE)
    detections.has_doorbell_entity(_CAMERA, _CAMERA_CODE)
    detections.device_event_consumed(_CAMERA, _CAMERA_CODE, None, press)
    assert graded == [
        (_CAMERA, _LOCK_CODE),
        (_CAMERA, _GARAGE_CODE),
        (_CAMERA, _CAMERA_CODE),
        (_CAMERA, _CAMERA_CODE),
        (_CAMERA, _CAMERA_CODE),
    ]


@pytest.mark.parametrize(
    ("serial", "product_code", "lock", "garage"),
    [
        (_CAMERA, _LOCK_CODE, True, False),  # a lock's code on a camera serial
        (_CAMERA, _GARAGE_CODE, False, True),
        (_LOCK_SN, _CAMERA_CODE, False, False),  # a camera's code on a lock serial
        (_CAMERA, None, False, False),  # no code: the serial's own, as before
        (_LOCK_SN, None, True, False),
    ],
)
def test_the_product_code_decides_lock_and_garage(
    serial: str, product_code: str | None, lock: bool, garage: bool
) -> None:
    """A device's lock and garage door grades are those of its product code."""
    assert detections.has_lock(serial, product_code) is lock
    assert detections.has_garage_doors(serial, product_code) is garage


async def test_setup_and_routing_grade_each_device_by_its_product_code(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    graded: _Calls,
) -> None:
    """Lock, cover, ring entities, the MQTT lock list and a press's routing all pass the
    product code the cloud lists for the device."""
    for device in fake_cloud.devices:
        if device.get("device_sn") == _CAMERA:
            device["device_new_pn"] = _CAMERA_CODE
    entry = await set_up_warm(hass, seed_warm_cache)
    at_setup = [call for call in graded if call[0] == _CAMERA]
    # lock.py, cover.py, the MQTT lock serials and the ring event each grade the camera.
    assert len(at_setup) >= 4
    assert set(at_setup) == {(_CAMERA, _CAMERA_CODE)}

    graded.clear()
    fake_station.push_camera_event(DetectionType.DOORBELL_PRESS)
    await wait_until(lambda: bool(graded))
    await hass.async_block_till_done()
    assert graded
    assert set(graded) == {(_CAMERA, _CAMERA_CODE)}

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
