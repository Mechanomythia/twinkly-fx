"""Config flow for Twinkly FX: nothing to fill in, it reuses the Twinkly integration."""

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

from .const import DOMAIN


class TwinklyFxConfigFlow(ConfigFlow, domain=DOMAIN):
    """Single-step flow."""

    VERSION = 1

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title="Twinkly FX", data={})
        return self.async_show_form(step_id="user")
