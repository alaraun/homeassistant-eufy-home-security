"""Live video of a standalone doorbell the library opens with a bare 1003 (T8203)."""

from __future__ import annotations

import struct
from collections.abc import AsyncIterator, Callable
from typing import Any, Final

import pytest
from conftest import entity_id_for, set_up_warm, wait_until
from eufy_home_security.devices import Support
from eufy_home_security.p2p.messages import STANDALONE_RECEIPT_LEN
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN
from homeassistant.components.button import SERVICE_PRESS
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant

from custom_components.eufy_home_security import detections
from custom_components.eufy_home_security.const import CAPTURE_LIVE_IMAGE_KEY

# A synthetic serial on the real product prefix of a Video Doorbell Dual (Wired).
SN: Final = "T8203P0000000001"
# The doorbell's device type (synthetic parameter block label).
DEVICE_TYPE: Final = 5


@pytest.fixture
async def fake_station() -> AsyncIterator[FakeStation]:
    station = FakeStation(
        serial=SN,
        cipher_id=98,
        receipt_len=STANDALONE_RECEIPT_LEN,
        guard_mode=1,
        params={DEVICE_TYPE: {1101: "61"}, 255: {1216: "Door"}},
    )
    station.sd_info = (0, 32000, 16000)  # answers setup's storage query at once
    await station.start()
    yield station
    station.stop()


@pytest.fixture
def fake_cloud(fake_station: FakeStation) -> FakeCloud:
    return FakeCloud(
        devices=[
            {
                "device_sn": SN,
                "device_type": DEVICE_TYPE,
                "device_name": "Door",
                "parent_sn": SN,
                "device_channel": DEVICE_TYPE,
                "p2p_did": SYNTHETIC.did,
                "local_ip": SYNTHETIC.station_ip,
                "params": [{"param_type": 1101, "param_value": "61", "update_time": 1.7e9}],
            }
        ],
        owner_ids={SN: fake_station.account_id},
        cipher_keys={SN: fake_station.ecc_private_key_hex},
    )


async def test_a_standalone_t8203_gets_live_video_and_its_live_image(
    hass: HomeAssistant,
    seed_warm_cache: Callable[..., None],
    built_clients: list[Any],
    fake_station: FakeStation,
) -> None:
    """The library grades its live stream declared, so it gets Capture live image; a
    press opens the doorbell with a bare 1003 on channel 0 and shows the live image."""
    entry = await set_up_warm(hass, seed_warm_cache)
    station = entry.runtime_data.coordinators[SN].station
    assert station.is_standalone
    assert station.live_support(SN).support is Support.DECLARED
    assert detections.has_live_image(station, SN)
    manager = entry.runtime_data.snapshots

    await hass.services.async_call(
        BUTTON_DOMAIN,
        SERVICE_PRESS,
        {ATTR_ENTITY_ID: entity_id_for(hass, BUTTON_DOMAIN, SN, CAPTURE_LIVE_IMAGE_KEY)},
        blocking=True,
    )
    await wait_until(lambda: manager.source_for(SN) == "live", timeout=20)
    await wait_until(lambda: not manager.busy, timeout=20)

    assert [body[:4] for _, body in fake_station.bare_live_opens] == [struct.pack("<I", 0)]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
