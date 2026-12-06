"""Config flow for Thames Water integration."""

from collections.abc import Mapping
from datetime import datetime, timedelta
import logging
from typing import Any

import voluptuous as vol
from thameswaterapi import AuthenticationError, ThamesWater

from homeassistant import config_entries
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import DOMAIN
from .sensor import INITIAL_HISTORY, LONDON_TZ

_LOGGER = logging.getLogger(__name__)


class ThamesWaterConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Thames Water."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialise the config flow."""
        self._credentials: dict = {}
        self._client: ThamesWater | None = None
        self._error: str | None = None
        self._meters: dict[str, str] = {}

    async def async_step_user(self, user_input=None):
        """Handle the initial step: collect credentials."""
        errors = {}
        if user_input is not None:
            self._credentials = user_input
            try:
                self._client = await self.hass.async_add_executor_job(
                    self._authenticate,
                    user_input["username"],
                    user_input["password"],
                )
            except AuthenticationError:
                _LOGGER.exception("Thames Water rejected the sign-in")
                errors["base"] = "invalid_auth"
            except Exception:
                _LOGGER.exception("Could not sign in to Thames Water")
                errors["base"] = "cannot_connect"
            else:
                return await self.async_step_meter()

        data_schema = vol.Schema(
            {
                vol.Required(
                    "username", description={"suggested_value": "email@example.com"}
                ): TextSelector(
                    TextSelectorConfig(
                        type=TextSelectorType.EMAIL, autocomplete="username"
                    )
                ),
                vol.Required("password"): str,
            }
        )

        return self.async_show_form(
            step_id="user", data_schema=data_schema, errors=errors
        )

    async def async_step_meter(self, user_input=None):
        """Ask which smart meter to read, and how much history to import."""
        assert self._client is not None

        if user_input is not None:
            # One meter has nothing to choose between, so it is not asked.
            key = (
                next(iter(self._meters))
                if len(self._meters) == 1
                else user_input["property"]
            )
            account_number, meter_id = key.split("/")
            import_from = datetime.now(LONDON_TZ).date() - timedelta(
                days=user_input["history_days"]
            )
            return self.async_create_entry(
                title="Thames Water",
                data={
                    **self._credentials,
                    "account_number": account_number,
                    "meter_id": meter_id,
                    "import_from": import_from.isoformat(),
                },
            )

        ok, self._meters = await self._fetch(self._list_meters, "list the meters")
        if not ok:
            return self._abort_reason()
        if not self._meters:
            return self.async_abort(reason="not_smart_metered")

        fields = {}
        if len(self._meters) > 1:
            fields[vol.Required("property")] = vol.In(self._meters)
        fields[vol.Required("history_days", default=INITIAL_HISTORY.days)] = vol.All(
            vol.Coerce(int), vol.Range(min=1)
        )
        return self.async_show_form(step_id="meter", data_schema=vol.Schema(fields))

    def _list_meters(self) -> dict[str, str]:
        """Name every meter of every smart-metered account by its address.

        Thames Water lists meters only for the account the session is scoped
        to, so each account is visited in turn (blocking).
        """
        assert self._client is not None
        meters = {}
        # A login with none listed at all reads the account its own token
        # names as the default.
        for number in self._client.get_account_numbers() or [
            self._client.account_number
        ]:
            self._client.account_number = number
            account = self._client.get_account()
            if not account.is_smart_metered:
                continue
            serials = self._client.get_meter_numbers()
            for serial in serials:
                label = account.property.address.fullAddress
                if len(serials) > 1:
                    label = f"{label}, meter {serial}"
                meters[f"{number}/{serial}"] = label
        return meters

    async def async_step_reauth(self, entry_data: Mapping[str, Any]):
        """Ask for the password again after Thames Water rejected it."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        """Collect the new password, and keep it only once it signs in."""
        entry = self._get_reauth_entry()
        errors = {}
        if user_input is not None:
            try:
                await self.hass.async_add_executor_job(
                    self._authenticate,
                    entry.data["username"],
                    user_input["password"],
                )
            except AuthenticationError:
                _LOGGER.exception("Thames Water rejected the sign-in")
                errors["base"] = "invalid_auth"
            except Exception:
                _LOGGER.exception("Could not sign in to Thames Water")
                errors["base"] = "cannot_connect"
            else:
                return self.async_update_reload_and_abort(
                    entry, data_updates=user_input
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required("password"): str}),
            description_placeholders={"username": entry.data["username"]},
            errors=errors,
        )

    async def _fetch(self, call, description: str):
        """Run a blocking client call, reporting whether it succeeded.

        `thameswaterapi` talks over `requests`, so every call belongs in an
        executor. A failure past the credentials form has no form to report
        against, and letting it escape leaves the user with nothing but an
        unexplained error, so the reason is kept for `_abort_reason`.

        Success is reported separately from the result, because an empty list
        is an answer these calls do give.
        """
        try:
            return True, await self.hass.async_add_executor_job(call)
        except AuthenticationError:
            _LOGGER.exception(
                "Thames Water rejected the session trying to %s", description
            )
            self._error = "invalid_auth"
        except Exception:
            _LOGGER.exception("Could not %s from Thames Water", description)
            self._error = "cannot_connect"
        return False, None

    def _abort_reason(self):
        """End the flow with the reason `_fetch` last recorded."""
        assert self._error is not None
        return self.async_abort(reason=self._error)

    @staticmethod
    def _authenticate(username: str, password: str) -> ThamesWater:
        """Authenticate with Thames Water (blocking, run in executor)."""
        client = ThamesWater(email=username, password=password)
        client.authenticate()
        return client
