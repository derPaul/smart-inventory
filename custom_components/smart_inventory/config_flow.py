"""Config flow for Smart Inventory (incl. e-mail accounts as subentries)."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_BLOCKED_SENDERS,
    CONF_CREATE_PLACEHOLDER,
    CONF_DEFAULT_DEPRECIATION_YEARS,
    CONF_EXCLUDE_KEYWORDS,
    CONF_FOLDERS,
    CONF_GMAIL_PURCHASES,
    CONF_INCLUDE_KEYWORDS,
    CONF_LOOKBACK_DAYS,
    CONF_MIN_PRICE,
    CONF_OLLAMA_MODEL,
    CONF_OLLAMA_URL,
    CONF_PROVIDER,
    CONF_RESIDUAL_PERCENT,
    CONF_SCAN_INTERVAL,
    DEFAULT_CREATE_PLACEHOLDER,
    DEFAULT_DEPRECIATION_YEARS,
    DEFAULT_FOLDERS,
    DEFAULT_LOOKBACK_DAYS,
    DEFAULT_MIN_PRICE,
    DEFAULT_OLLAMA_MODEL,
    DEFAULT_RESIDUAL_PERCENT,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    PROVIDERS,
    SUBENTRY_MAIL,
)
from .mail_fetch import IMAP_SERVERS, MailAuthError, MailConnectionError, check_login
from .mail_parser import (
    DEFAULT_BLOCKED_SENDERS,
    DEFAULT_EXCLUDE_KEYWORDS,
    DEFAULT_INCLUDE_KEYWORDS,
)


def _number(min_: float, max_: float, step: float, unit: str | None = None):
    config = selector.NumberSelectorConfig(
        min=min_, max=max_, step=step, mode=selector.NumberSelectorMode.BOX
    )
    if unit:
        config["unit_of_measurement"] = unit
    return selector.NumberSelector(config)


def _value_schema(options: dict[str, Any]) -> dict:
    return {
        vol.Required(
            CONF_DEFAULT_DEPRECIATION_YEARS,
            default=options.get(CONF_DEFAULT_DEPRECIATION_YEARS, DEFAULT_DEPRECIATION_YEARS),
        ): _number(1, 50, 0.5),
        vol.Required(
            CONF_RESIDUAL_PERCENT,
            default=options.get(CONF_RESIDUAL_PERCENT, DEFAULT_RESIDUAL_PERCENT),
        ): _number(0, 100, 1, "%"),
    }


def _mail_schema(options: dict[str, Any]) -> dict:
    multiline = selector.TextSelector(selector.TextSelectorConfig(multiline=True))
    return {
        vol.Required(
            CONF_SCAN_INTERVAL,
            default=options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
        ): _number(0, 1440, 5, "min"),
        vol.Required(
            CONF_LOOKBACK_DAYS,
            default=options.get(CONF_LOOKBACK_DAYS, DEFAULT_LOOKBACK_DAYS),
        ): _number(1, 3650, 1, "d"),
        vol.Required(
            CONF_INCLUDE_KEYWORDS,
            default=options.get(CONF_INCLUDE_KEYWORDS, ", ".join(DEFAULT_INCLUDE_KEYWORDS)),
        ): multiline,
        vol.Optional(
            CONF_EXCLUDE_KEYWORDS,
            default=options.get(CONF_EXCLUDE_KEYWORDS, ", ".join(DEFAULT_EXCLUDE_KEYWORDS)),
        ): multiline,
        vol.Optional(
            CONF_BLOCKED_SENDERS,
            default=options.get(CONF_BLOCKED_SENDERS, ", ".join(DEFAULT_BLOCKED_SENDERS)),
        ): multiline,
        vol.Required(
            CONF_MIN_PRICE,
            default=options.get(CONF_MIN_PRICE, DEFAULT_MIN_PRICE),
        ): _number(0, 100000, 1, "€"),
        vol.Required(
            CONF_CREATE_PLACEHOLDER,
            default=options.get(CONF_CREATE_PLACEHOLDER, DEFAULT_CREATE_PLACEHOLDER),
        ): selector.BooleanSelector(),
        vol.Optional(
            CONF_OLLAMA_URL,
            description={"suggested_value": options.get(CONF_OLLAMA_URL)},
        ): selector.TextSelector(
            selector.TextSelectorConfig(type=selector.TextSelectorType.URL)
        ),
        vol.Optional(
            CONF_OLLAMA_MODEL,
            default=options.get(CONF_OLLAMA_MODEL, DEFAULT_OLLAMA_MODEL),
        ): selector.TextSelector(),
    }


class SmartInventoryConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(
                title="Smart Inventory", data={}, options=user_input
            )
        return self.async_show_form(
            step_id="user", data_schema=vol.Schema(_value_schema({}))
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return SmartInventoryOptionsFlow()

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        return {SUBENTRY_MAIL: MailAccountSubentryFlow}


class SmartInventoryOptionsFlow(OptionsFlow):
    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        options = dict(self.config_entry.options)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({**_value_schema(options), **_mail_schema(options)}),
        )


class MailAccountSubentryFlow(ConfigSubentryFlow):
    """Add or change an IMAP mailbox that is scanned for purchases."""

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}

    async def _validate(self, data: dict[str, Any]) -> dict[str, str]:
        try:
            await self.hass.async_add_executor_job(
                check_login,
                data[CONF_HOST],
                int(data[CONF_PORT]),
                data[CONF_USERNAME],
                data[CONF_PASSWORD],
            )
        except MailAuthError:
            return {"base": "invalid_auth"}
        except (MailConnectionError, OSError):
            return {"base": "cannot_connect"}
        return {}

    def _duplicate(self, username: str, ignore: str | None = None) -> bool:
        return any(
            sub.data.get(CONF_USERNAME, "").lower() == username.lower()
            for sub in self._get_entry().subentries.values()
            if sub.subentry_type == SUBENTRY_MAIL and sub.subentry_id != ignore
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            if self._duplicate(user_input[CONF_USERNAME]):
                return self.async_abort(reason="already_configured")
            self._data = dict(user_input)
            provider = user_input[CONF_PROVIDER]
            if provider == "other":
                return await self.async_step_server()
            self._data[CONF_HOST], self._data[CONF_PORT] = IMAP_SERVERS[provider]
            errors = await self._validate(self._data)
            if not errors:
                return self.async_create_entry(
                    title=self._data[CONF_USERNAME], data=self._data
                )

        provider = (user_input or {}).get(CONF_PROVIDER, "gmail")
        schema = vol.Schema(
            {
                vol.Required(CONF_PROVIDER, default=provider): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=list(PROVIDERS),
                        translation_key="provider",
                        mode=selector.SelectSelectorMode.LIST,
                    )
                ),
                vol.Required(CONF_USERNAME): selector.TextSelector(
                    selector.TextSelectorConfig(
                        type=selector.TextSelectorType.EMAIL, autocomplete="username"
                    )
                ),
                vol.Required(CONF_PASSWORD): selector.TextSelector(
                    selector.TextSelectorConfig(
                        type=selector.TextSelectorType.PASSWORD,
                        autocomplete="current-password",
                    )
                ),
                vol.Required(
                    CONF_FOLDERS, default=DEFAULT_FOLDERS.get(provider, "INBOX")
                ): selector.TextSelector(),
                vol.Optional(CONF_GMAIL_PURCHASES, default=False): selector.BooleanSelector(),
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, user_input or {}),
            errors=errors,
        )

    async def async_step_server(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            self._data.update(user_input)
            errors = await self._validate(self._data)
            if not errors:
                return self.async_create_entry(
                    title=self._data[CONF_USERNAME], data=self._data
                )
        return self.async_show_form(
            step_id="server",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_HOST, default=self._data.get(CONF_HOST, "")): str,
                    vol.Required(CONF_PORT, default=self._data.get(CONF_PORT, 993)): int,
                }
            ),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        subentry = self._get_reconfigure_subentry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {**subentry.data, **user_input}
            if not data.get(CONF_PASSWORD):
                data[CONF_PASSWORD] = subentry.data[CONF_PASSWORD]
            errors = await self._validate(data)
            if not errors:
                return self.async_update_and_abort(
                    self._get_entry(), subentry, data=data
                )
        fields: dict[Any, Any] = {
            vol.Optional(CONF_PASSWORD): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
            ),
            vol.Required(
                CONF_FOLDERS, default=subentry.data.get(CONF_FOLDERS, "INBOX")
            ): selector.TextSelector(),
        }
        if str(subentry.data.get(CONF_HOST, "")).lower().endswith("gmail.com"):
            fields[
                vol.Optional(
                    CONF_GMAIL_PURCHASES,
                    default=bool(subentry.data.get(CONF_GMAIL_PURCHASES, False)),
                )
            ] = selector.BooleanSelector()
        fields[vol.Required(CONF_HOST, default=subentry.data[CONF_HOST])] = str
        fields[vol.Required(CONF_PORT, default=subentry.data[CONF_PORT])] = int
        return self.async_show_form(
            step_id="reconfigure", data_schema=vol.Schema(fields), errors=errors
        )
