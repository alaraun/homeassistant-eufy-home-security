"""A fake eufy cloud that tells sign-in countries apart, and the steps tests take on it.

Estonia (``EE``) lists the fake station, Switzerland and Germany one motion sensor each
behind it, so every country's device is a device row of the entry.
"""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from typing import Any, Final

import pytest
from conftest import SENSOR_SN, add_entry, setup_entry, stamp_product_codes
from eufy_home_security import CommunicationError, EufySecurity, SessionCache
from eufy_home_security.cloud import const as cloud_const
from eufy_home_security.testing import (
    SYNTHETIC,
    FakeCloud,
    FakeStation,
    camera_device,
    warm_store,
)
from eufy_home_security.testing import cloud as testing_cloud
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry

from custom_components.eufy_home_security import runtime
from custom_components.eufy_home_security.const import (
    CONF_COUNTRY,
    CONF_EXTRA_COUNTRIES,
    DOMAIN,
)

CODE: Final = "123456"
# An answer eufy refuses outright: it ends that sign-in, where a wrong one is asked again.
REFUSED_CODE: Final = "999999"
CAPTCHA_ANSWER: Final = "Qz7k"
PICTURE: Final = "data:image/png;base64,iVBORw0KGgoSYNTHETIC+/w=="
CH_SENSOR: Final = SENSOR_SN
DE_SENSOR: Final = f"{SENSOR_SN[:-1]}{(int(SENSOR_SN[-1]) + 1) % 10}"
_HOMES: Final = {"EE": "eu", "CH": "eu", "DE": "eu"}
_REFUSALS: Final = {
    "login": (401, 401),
    "body": (200, 26502),
    "password": (200, int(cloud_const.CloudCode.EMAIL_OR_PASSWORD_ERROR)),
    "password+session": (200, int(cloud_const.CloudCode.EMAIL_OR_PASSWORD_ERROR)),
}
_LIST_PATHS: Final = (
    cloud_const.DEVICES_PATH,
    cloud_const.HOUSES_PATH,
)
_token: ContextVar[str] = ContextVar("country_cloud_token", default="")


class CountryCloud:
    """``cloud`` answering per country. ``answer`` names what a country meets: ``code`` or
    ``captcha`` (a question at each sign-in), ``login`` (HTTP 401), ``body`` (a plain
    refusal) or ``password`` (the password refused), ``session`` (its session is refused), ``code+session``
    and ``password+session`` (both), ``replaced`` (another client took its session over),
    ``offline`` (no answer). ``logins``, ``codes`` and ``lists`` hold the country of each
    sign-in, e-mailed code and device list asked. ``picture`` is what a captcha shows. While
    ``gate`` is an event, each sign-in waits for it."""

    def __init__(self, cloud: FakeCloud, station: FakeStation) -> None:
        self.cloud = cloud
        self.answer: dict[str, str] = {}
        self.logins: list[str] = []
        self.codes: list[str] = []
        self.lists: list[str] = []
        self.pictures = 0
        self.picture = PICTURE
        self.captchas: dict[str, str] = {}
        self.gate: asyncio.Event | None = None
        self.devices = {
            "EE": list(cloud.devices),
            "CH": [camera_device(CH_SENSOR, station_sn=station.serial, channel=1, name="Alps")],
            "DE": [camera_device(DE_SENSOR, station_sn=station.serial, channel=2, name="Rhine")],
        }
        for channel in (1, 2):
            station.params[channel] = {1101: "32", 1141: "-70"}
        cloud.country_regions = dict(_HOMES)
        for code in ("CH", "DE"):
            cloud.region_devices[f"eu:{code}"] = self.devices[code]
        self._real = cloud._answer

    def country(self) -> str:
        """The country whose session or sign-in carries the current request."""
        token = _token.get()
        if token.startswith("token-"):
            return token.removeprefix("token-")
        return cloud_const.scope_country(testing_cloud._request_region.get()) or "EE"

    async def handle(self, path: str, payload: Any) -> Any:
        if path == cloud_const.LOGIN_PATH:
            return await self._login(path, payload)
        if path == cloud_const.SEND_VERIFY_CODE_PATH:
            country = cloud_const.scope_country(testing_cloud._request_region.get())
            self.codes.append(country or "EE")
            return None
        if path == cloud_const.CAPTCHA_PATH:
            self.pictures += 1
            country = cloud_const.scope_country(testing_cloud._request_region.get()) or "EE"
            self.captchas[country] = f"cap-{self.pictures}"
            return {"captcha_id": self.captchas[country], "item": self.picture}
        if path in _LIST_PATHS:
            country = self.country()
            how = self.answer.get(country, "")
            if path == cloud_const.DEVICES_PATH:
                self.lists.append(country)
            if how == "offline":
                raise CommunicationError("down")
            if how == "replaced":
                code = int(cloud_const.CloudCode.SESSION_REPLACED)
                raise testing_cloud._Refusal(FakeCloud.refusal(401, code, "kicked out"))
            if how.endswith("session"):
                self.cloud.call_errors = [FakeCloud.refusal(401, 401, "refused")]
            result = await self._real(path, payload)
            if path == cloud_const.DEVICES_PATH and not payload.get("house_id"):
                return {"devices": [self.cloud._with_owner(d) for d in self.devices[country]]}
            return result
        return await self._real(path, payload)

    async def _login(self, path: str, payload: Any) -> Any:
        country = str(payload["ab"])
        how = self.answer.get(country, "")
        if how == "offline":
            raise CommunicationError("down")
        self.logins.append(country)
        if self.gate is not None:
            await self.gate.wait()
        if how in _REFUSALS:
            status, code = _REFUSALS[how]
            raise testing_cloud._Refusal(FakeCloud.refusal(status, code, "no"))
        result = {**await self._real(path, payload), "auth_token": f"token-{country}"}
        if how.startswith("code") and not payload.get("verify_code"):
            return {**result, "fa_info": {"info": "use verify code for 2fa", "step": 26052}}
        return result

    def forget_calls(self) -> None:
        for calls in (self.logins, self.codes, self.lists):
            calls.clear()


def install(
    monkeypatch: pytest.MonkeyPatch, cloud: FakeCloud, station: FakeStation
) -> CountryCloud:
    """Put a :class:`CountryCloud` behind every client of ``cloud``."""
    fake = CountryCloud(cloud, station)
    real_call = testing_cloud._FakeCloudApi._call

    async def call(self: Any, host: str, path: str, payload: Any, identity: Any, **kw: Any) -> Any:
        token = _token.set(identity.auth_token or "")
        try:
            return await real_call(self, host, path, payload, identity, **kw)
        finally:
            _token.reset(token)

    real_login = testing_cloud._FakeCloudApi._send_login

    async def send_login(self: Any, identity: Any, wrapped: Any, ab: str, answer: Any) -> Any:
        if answer.get("verify_code") not in (None, "", CODE):
            fake.logins.append(ab)
            if answer["verify_code"] == REFUSED_CODE:
                raise FakeCloud.refusal(*_REFUSALS["password"], "no")
            code = int(cloud_const.CloudCode.VERIFY_CODE_ERROR)
            return code, {"code": code, "msg": "wrong code", "data": {}}, {}
        right = (fake.captchas.get(ab), CAPTCHA_ANSWER)
        if fake.answer.get(ab) == "captcha" and right != (
            answer.get("captcha_id"),
            answer.get("answer"),
        ):
            fake.logins.append(ab)
            wrong = cloud_const.CloudCode.LOGIN_CAPTCHA_ERROR
            code = int(wrong if answer.get("answer") else cloud_const.CloudCode.LOGIN_NEED_CAPTCHA)
            return code, {"code": code, "msg": "captcha", "data": {}}, {}
        return await real_login(self, identity, wrapped, ab, answer)

    monkeypatch.setattr(testing_cloud._FakeCloudApi, "_send_login", send_login)
    monkeypatch.setattr(testing_cloud._FakeCloudApi, "_call", call)
    monkeypatch.setattr(cloud, "_answer", fake.handle)
    return fake


async def set_up_countries(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    fake: CountryCloud,
    *countries: str,
) -> MockConfigEntry:
    """The account's entry, set up and signed in with ``countries``, the login country first;
    its sign-ins no longer count for the library's 3 in 6 hours."""
    stamp_product_codes(fake.cloud)
    data = warm_store(email=SYNTHETIC.email, cloud=fake.cloud, country=countries).data
    assert data is not None
    data["throttle"].pop("logins", None)
    for scope, session in data["cloud"]["sessions"].items():
        session["auth_token"] = f"token-{cloud_const.scope_country(scope) or countries[0]}"
    key = runtime.store_key(SYNTHETIC.email)
    hass_storage[key] = {"version": 1, "minor_version": 1, "key": key, "data": data}
    entry = add_entry(hass, options=country_options(*countries))
    assert await setup_entry(hass, entry)
    fake.forget_calls()
    return entry


def country_options(*countries: str) -> dict[str, Any]:
    return {CONF_COUNTRY: countries[0], CONF_EXTRA_COUNTRIES: list(countries[1:])}


async def change_countries(hass: HomeAssistant, entry: MockConfigEntry, *countries: str) -> None:
    """Save other sign-in countries, as the options form does, and let the reload finish."""
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, **country_options(*countries)}
    )
    runtime.request_rescan_at_setup(hass, entry.entry_id)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()


async def cached(hass: HomeAssistant) -> SessionCache:
    cache = SessionCache(runtime.cache_store(hass, SYNTHETIC.email), SYNTHETIC.email)
    await cache.async_load()
    return cache


async def hours_later(hass: HomeAssistant, built: list[EufySecurity]) -> None:
    """The sign-ins so far no longer count for the library's 3 in 6 hours."""
    built[-1].cache.section("throttle").pop("logins", None)
    await built[-1].cache.async_save()


def reauth_flows(hass: HomeAssistant) -> list[Any]:
    return [
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"].get("source") == SOURCE_REAUTH
    ]


def device_rows(hass: HomeAssistant, entry: ConfigEntry[Any]) -> set[str]:
    """The serials of the entry's device rows, without the account's own device."""
    return {
        value
        for device in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        for domain, value in device.identifiers
        if domain == DOMAIN and value != entry.entry_id
    }


async def repairs_manager(hass: HomeAssistant) -> Any:
    from homeassistant.components.repairs import repairs_flow_manager

    assert await async_setup_component(hass, "repairs", {})
    return repairs_flow_manager(hass)


async def open_fix(hass: HomeAssistant, issue_id: str) -> Any:
    manager = await repairs_manager(hass)
    return await manager.async_init(DOMAIN, context={"issue_id": issue_id})


async def confirm_fix(hass: HomeAssistant, issue_id: str) -> Any:
    form = await open_fix(hass, issue_id)
    return await (await repairs_manager(hass)).async_configure(form["flow_id"], {})
