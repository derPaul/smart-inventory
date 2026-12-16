"""Config flow for Smart Inventory."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_DEFAULT_DEPRECIATION_YEARS,
    CONF_RESIDUAL_PERCENT,
    DEFAULT_DEPRECIATION_YEARS,
    DEFAULT_RESIDUAL_PERCENT,
    DOMAIN,
)


def _options_schema(options: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(
                CONF_DEFAULT_DEPRECIATION_YEARS,
                default=options.get(
                    CONF_DEFAULT_DEPRECIATION_YEARS, DEFAULT_DEPRECIATION_YEARS
                ),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=1, max=50, step=0.5, mode=selector.NumberSelectorMode.BOX
                )
            ),
            vol.Required(
                CONF_RESIDUAL_PERCENT,
                default=options.get(CONF_RESIDUAL_PERCENT, DEFAULT_RESIDUAL_PERCENT),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0,
                    max=100,
                    step=1,
                    unit_of_measurement="%",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
        }
    )


class SmartInventoryConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(
                title="Smart Inventory", data={}, options=user_input
            )
        return self.async_show_form(step_id="user", data_schema=_options_schema({}))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return SmartInventoryOptionsFlow()


class SmartInventoryOptionsFlow(OptionsFlow):
    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        return self.async_show_form(
            step_id="init", data_schema=_options_schema(dict(self.config_entry.options))
        )
