"""The mode table a HomeBase stores as one of its own parameters."""

from __future__ import annotations

import json
from typing import Final

from eufy_home_security import GuardMode
from eufy_home_security.p2p.station_config_codecs import (
    PRO_ALARM_MODE_TABLE_PARAMS,
    STORED_MODE_TABLE_PARAMS,
    encode_stored_mode_table,
)

AWAY_TABLE_PARAM: Final = STORED_MODE_TABLE_PARAMS[GuardMode.AWAY]
# The same on a HomeBase Professional S1.
PRO_AWAY_TABLE_PARAM: Final = PRO_ALARM_MODE_TABLE_PARAMS[GuardMode.AWAY]


def stored_away_table(action: int) -> str:
    """The stored Away table: the camera on channel 0 with ``action``, no delays."""
    no_delay = {"channel_list": [], "delay_time": 0}
    body = {
        "mode_id": int(GuardMode.AWAY),
        "devices": [{"device_channel": 0, "action": action}],
        "count_down_alarm": no_delay,
        "count_down_arm": no_delay,
    }
    return encode_stored_mode_table(json.dumps(body).encode())
