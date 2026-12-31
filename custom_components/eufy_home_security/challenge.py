"""The forms that answer eufy's questions at a sign-in: an e-mailed code, or a captcha."""

from __future__ import annotations

import logging
import re
from typing import Final

import probatio as vol
from homeassistant.helpers.selector import (
    BooleanSelector,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import CONF_CAPTCHA_ANSWER, CONF_NEW_CAPTCHA, CONF_VERIFY_CODE

_LOGGER = logging.getLogger(__name__)

VERIFY_CODE_SCHEMA = vol.Schema(
    {vol.Required(CONF_VERIFY_CODE): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT))}
)

# Both optional: the frontend refuses a submit while a required field is empty, and the
# new-picture switch must submit on its own.
CAPTCHA_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_CAPTCHA_ANSWER): TextSelector(
            TextSelectorConfig(type=TextSelectorType.TEXT)
        ),
        vol.Optional(CONF_NEW_CAPTCHA, default=False): BooleanSelector(),
    }
)
NO_PICTURE_SCHEMA = vol.Schema({vol.Optional(CONF_NEW_CAPTCHA, default=True): BooleanSelector()})

# The only pictures put into the captcha step's markdown description, matched whole
# after whitespace is removed (base64 wrapped at 76 columns decodes the same).
_CAPTCHA_IMAGE: Final = re.compile(r"data:image/(png|jpeg|gif);base64,[A-Za-z0-9+/=]+")
# What a refused picture's log line may name of its data URI prefix.
_PICTURE_PREFIX: Final = re.compile(r"[A-Za-z0-9/;:+.-]{1,40}")
_BASE64: Final = re.compile(r"[A-Za-z0-9+/=]*")


def shown_picture(image: str) -> str | None:
    """``image`` without whitespace when it is a whole image data URI, else None.

    A refused picture is logged at DEBUG by its shape only (length, the data URI prefix
    when it looks like one, whitespace and characters outside base64), never its content.
    """
    compact = "".join(image.split())
    if _CAPTCHA_IMAGE.fullmatch(compact):
        return compact
    head, comma, body = compact.partition(",")
    if not comma:
        prefix, body = "none", compact
    else:
        prefix = head if _PICTURE_PREFIX.fullmatch(head) else "other"
    _LOGGER.debug(
        "eufy's captcha picture is not shown: %d chars, prefix %s, whitespace %s, "
        "outside base64 %s",
        len(image),
        prefix,
        compact != image,
        not _BASE64.fullmatch(body),
    )
    return None
