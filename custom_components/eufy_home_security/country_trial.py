"""New eufy sign-in countries in the options dialog: tried with eufy, then saved."""

from __future__ import annotations

import asyncio
import logging
import math
import re
from abc import abstractmethod
from collections.abc import Coroutine, Iterable, Mapping
from typing import Any

import probatio as vol
from homeassistant.config_entries import (
    ConfigEntryState,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.helpers import device_registry as dr

from eufy_home_security import (
    AuthenticationError,
    CountryRefusal,
    CountryRefusedError,
    CountryTrial,
    EufySecurityError,
    LoginCaptcha,
    LoginChallengeError,
    LoginVerificationError,
    NoCachedSessionError,
    RateLimitedError,
    redact_serial,
)
from eufy_home_security.cloud.const import scope_country

from . import errors, runtime
from .challenge import CAPTCHA_SCHEMA, NO_PICTURE_SCHEMA, VERIFY_CODE_SCHEMA, shown_picture
from .const import CONF_CAPTCHA_ANSWER, CONF_NEW_CAPTCHA, CONF_VERIFY_CODE, DOMAIN
from .country_names import country_name

_LOGGER = logging.getLogger(__name__)

type _Outcome = CountryTrial | LoginCaptcha | EufySecurityError | None


def wait_text(seconds: float | None) -> str:
    """How long to wait, rounded up, in minutes below two hours."""
    if seconds is None:
        return "a few hours"
    minutes = max(1, math.ceil(seconds / 60))
    if minutes < 120:
        return f"{minutes} minute{'s' if minutes > 1 else ''}"
    return f"{math.ceil(seconds / 3600)} hours"


class CountryTrialSteps(OptionsFlowWithReload):
    """The steps between a submit that changes the sign-in countries and its save.

    Everything runs on the loaded entry's own client, which stays in use. A new country is
    saved only once eufy has listed its devices. A change that names no new one is saved
    whatever eufy answers; it is asked, without a sign-in, only to learn which devices go. A
    stored country that still waits is new only beside another new one, or when none of the
    chosen ones is in use. Otherwise it is left out of the question, and the devices named may
    stay until it is served.
    """

    _entry: runtime.EufyConfigEntry
    _data: runtime.EufyRuntimeData
    _entered: dict[str, Any]
    _codes: list[str]
    _new: list[str]
    _task: asyncio.Task[_Outcome]
    _progress_action = "try_countries"
    _asked: LoginChallengeError | None = None
    _question_errors: dict[str, str]
    _going: str
    _confirm: str
    # What the options form shows after a failed try: the values entered, the error key and
    # the texts' placeholders.
    _refused: tuple[dict[str, Any], str, dict[str, str]] | None = None

    @abstractmethod
    def _save_options(self, entered: dict[str, Any]) -> ConfigFlowResult:
        """Save the options ``entered`` and end the dialog."""

    @abstractmethod
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The options form, with ``_refused`` in it."""

    async def _async_start_trial(self, entered: dict[str, Any]) -> ConfigFlowResult:
        """Try the countries of the options ``entered``; the entry is loaded."""
        self._entry = self.config_entry
        self._data = self._entry.runtime_data
        self._entered = entered
        self._codes, self._new = self._countries(entered), []
        self._asked = self._refused = None
        self._confirm = "remove_devices"
        return await self._async_run("try_countries", self._async_try_countries())

    def _countries(self, options: Mapping[str, Any]) -> list[str]:
        countries = runtime.login_countries(self.hass, options)
        return [countries] if isinstance(countries, str) else countries

    async def _async_run(
        self, action: str, call: Coroutine[Any, Any, _Outcome]
    ) -> ConfigFlowResult:
        """Run ``call`` behind the progress step ``action`` names; ``tried`` goes on from it.

        Nothing is awaited before the task is there, so a second submit finds this step."""
        self._progress_action = action
        self._task = self.hass.async_create_task(call, f"{DOMAIN} {action}")
        return await self.async_step_try_countries()

    async def async_step_try_countries(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Wait for eufy. Home Assistant cancels the task when the dialog closes."""
        if self._task.done():
            return self.async_show_progress_done(next_step_id="tried")
        return self.async_show_progress(
            step_id="try_countries",
            progress_action=self._progress_action,
            progress_task=self._task,
        )

    async def _async_try_countries(self, **answer: str | None) -> _Outcome:
        """What eufy says to the countries; None when it need not be asked."""
        eufy = self._data.eufy
        try:
            if not answer:
                status = await eufy.async_cloud_status()
                login_country = eufy.cloud.login_country
                main = login_country.code if login_country is not None else None
                in_use = {
                    scope_country(scope) or main
                    for scope, region in status.regions.items()
                    if region.devices is not None  # eufy has listed it
                }
                if not in_use or not any(self._codes):  # no first list yet, or none chosen
                    return None
                new = [code for code in self._codes if code not in in_use]
                stored = self._countries(self._entry.options)
                if new and in_use.intersection(self._codes) and set(new) <= set(stored):
                    # A stored one still waits. The reload may find it served, or eufy may
                    # never serve it: either way the devices of a removed country can go.
                    self._confirm = "remove_devices_waiting"
                    kept = [code for code in self._codes if code in in_use]
                    return await eufy.async_try_countries(kept, login=False)
                self._new = new
            return await eufy.async_try_countries(self._codes, login=bool(self._new), **answer)
        except EufySecurityError as err:
            return err

    async def _async_new_picture(self, asked: LoginChallengeError) -> _Outcome:
        try:
            return await self._data.eufy.async_new_captcha(
                login_id=asked.login_id or None, scope=asked.region
            )
        except EufySecurityError as err:
            return err

    def _entry_changed(self) -> bool:
        """Whether the entry was unloaded, reloaded or removed since the submit: Home Assistant
        leaves this dialog open then."""
        entry = self._entry
        return entry.state is not ConfigEntryState.LOADED or entry.runtime_data is not self._data

    async def async_step_tried(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Go on from what eufy said: a question, the options form, the devices that go, or
        the save."""
        outcome = self._task.result()
        if self._entry_changed():
            return self.async_abort(reason="entry_reloaded")
        if isinstance(outcome, LoginCaptcha):
            assert self._asked is not None
            self._asked = LoginChallengeError(
                "captcha",
                login_id=self._asked.login_id,
                captcha_id=outcome.captcha_id,
                captcha_image=outcome.captcha_image,
                region=self._asked.region,
            )
            return self._question_form({})
        if isinstance(outcome, EufySecurityError) and self._new:
            if isinstance(outcome, LoginChallengeError):
                return self._question(outcome)
            if self._progress_action == "new_picture":
                return self._question_form({"base": "picture_failed"})
            if not isinstance(outcome, NoCachedSessionError):  # no first device list yet: saved
                return await self._async_refused(outcome)
        if isinstance(outcome, CountryTrial) and (going := self._registered(outcome)):
            self._going = errors.markdown_list(going)
            return await self.async_step_remove_devices()
        return self._save_options(self._entered)

    def _registered(self, trial: CountryTrial) -> list[str]:
        """The names of the devices that go and that Home Assistant has."""
        registry = dr.async_get(self.hass)
        names = [
            row.name_by_user or row.name or redact_serial(device.device_sn)
            for device in trial.removed
            if (
                row := registry.async_get_device_by_identifier(
                    (DOMAIN, device.device_sn), self._entry.entry_id
                )
            )
        ]
        return sorted(names, key=_by_number)

    async def async_step_remove_devices(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Name the devices that go with the countries, before the save."""
        if user_input is None:
            return self.async_show_form(
                step_id=self._confirm,
                data_schema=vol.Schema({}),
                description_placeholders={"devices": self._going},
            )
        if self._entry_changed():
            return self.async_abort(reason="entry_reloaded")
        return self._save_options(self._entered)

    async_step_remove_devices_waiting = async_step_remove_devices

    # ── eufy's questions ─────────────────────────────────────────────────────

    def _question(self, err: LoginChallengeError) -> ConfigFlowResult:
        """Ask what ``err`` asks. The same question of the same country again means that eufy
        did not take the answer."""
        before, self._asked = self._asked, err
        if before is None or (before.kind, before.region) != (err.kind, err.region):
            return self._question_form({})
        if err.kind == "captcha":
            return self._question_form({"base": "invalid_captcha"})
        return self._question_form({"base": "invalid_verify_code"})

    def _question_form(self, form_errors: dict[str, str]) -> ConfigFlowResult:
        asked = self._asked
        assert asked is not None
        self._question_errors = form_errors
        placeholders = {"country": errors.markdown_literal(self._names(asked.region))}
        schema = VERIFY_CODE_SCHEMA
        step_id = "verify_code" if asked.code_requested else "verify_code_sent"
        if asked.kind == "captcha":
            schema, step_id = NO_PICTURE_SCHEMA, "captcha_no_picture"
            if (picture := shown_picture(asked.captcha_image)) is not None:
                schema, step_id = CAPTCHA_SCHEMA, "captcha"
                placeholders["captcha_image"] = picture
        return self.async_show_form(
            step_id=step_id,
            data_schema=schema,
            errors=form_errors,
            description_placeholders=placeholders,
        )

    async def async_step_verify_code(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The e-mailed code, answered on the same client."""
        if user_input is None:
            return self._question_form(self._question_errors)
        if not (code := str(user_input[CONF_VERIFY_CODE]).strip()):
            return self._question_form({CONF_VERIFY_CODE: "verify_code_missing"})
        return await self._async_answer(verify_code=code)

    async_step_verify_code_sent = async_step_verify_code

    async def async_step_captcha(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The characters of the picture, or another picture, which costs no sign-in."""
        if user_input is None:
            return self._question_form(self._question_errors)
        assert self._asked is not None
        if user_input.get(CONF_NEW_CAPTCHA):
            if self._entry_changed():
                return self.async_abort(reason="entry_reloaded")
            return await self._async_run("new_picture", self._async_new_picture(self._asked))
        if not (typed := "".join(str(user_input.get(CONF_CAPTCHA_ANSWER) or "").split())):
            return self._question_form({CONF_CAPTCHA_ANSWER: "captcha_missing"})
        return await self._async_answer(captcha_id=self._asked.captcha_id, captcha_answer=typed)

    async def async_step_captcha_no_picture(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Only another picture can be asked for."""
        if user_input is not None and not user_input[CONF_NEW_CAPTCHA]:
            return self._question_form({CONF_NEW_CAPTCHA: "new_picture_off"})
        return await self.async_step_captcha(user_input)

    async def _async_answer(self, **answer: str) -> ConfigFlowResult:
        assert self._asked is not None
        login_id = self._asked.login_id or None
        return await self._async_run(
            "try_countries", self._async_try_countries(**answer, login_id=login_id)
        )

    # ── a try that failed ────────────────────────────────────────────────────

    def _names(self, scope: str | None = None) -> str:
        """The country of a login scope by name; without a scope every new country."""
        if scope is None:
            return _joined(self._new)
        in_use = self._data.eufy.cloud.login_country
        return _joined([scope_country(scope) or (in_use.code if in_use is not None else scope)])

    async def _async_refused(self, err: EufySecurityError) -> ConfigFlowResult:
        """The options form again, with everything entered and why nothing was saved."""
        names, wait, level = self._names(), "", logging.DEBUG
        if self._data.eufy.session_replaced:  # also met as the refusal of a country in use
            key = "country_session_replaced"
            errors.raise_session_replaced_issue(self.hass, self._entry)
        elif isinstance(err, CountryRefusedError):
            key, names = f"country_{err.reason}", _joined([err.country])
            if err.country not in self._new:  # in use, so another country is no way out
                password = err.reason is CountryRefusal.PASSWORD
                key = "country_in_use_password" if password else "country_in_use_refused"
        elif isinstance(err, LoginVerificationError):
            key, names = "country_code_refused", self._names(err.region or None)
        elif isinstance(err, AuthenticationError):
            key = "country_no_password"
        elif isinstance(err, RateLimitedError):
            key, names, wait = "country_limited", self._names(err.scope), wait_text(err.retry_after)
            if err.origin == "budget":
                several = len(self._new) > 1
                key = "country_sign_ins_spent_several" if several else "country_sign_ins_spent"
        else:
            key, level = "country_not_finished", logging.WARNING
        _LOGGER.log(level, "New sign-in countries not saved: %s: %s", type(err).__name__, err)
        self._refused = (self._entered, key, {"country": names, "wait": wait})
        return await self.async_step_init()


def _by_number(name: str) -> list[str | int]:
    """Sorts Camera 2 before Camera 10: every second part is a number."""
    parts = re.split(r"(\d+)", name)
    return [int(part) if index % 2 else part for index, part in enumerate(parts)]


def _joined(codes: Iterable[str]) -> str:
    return ", ".join(country_name(code) for code in codes)
