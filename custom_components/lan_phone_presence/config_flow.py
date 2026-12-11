"""Set up, reconfigure, and tune a phone from the Home Assistant UI."""

from ipaddress import IPv4Address
from typing import Any
from uuid import uuid4

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_HOST, CONF_NAME
from homeassistant.core import callback

from .const import (
    CONF_ARP_WAIT,
    CONF_ARRIVAL_RECHECK_INTERVAL,
    CONF_AWAY_WINDOW,
    CONF_DIRECT_ARP,
    CONF_EXPECTED_MAC,
    CONF_HOME_HITS,
    CONF_HOME_SCAN_INTERVAL,
    CONF_HOME_WINDOW,
    CONF_ICMP,
    CONF_SCAN_INTERVAL,
    CONF_UDP,
    CONF_UDP_INTERVAL,
    CONF_UDP_PORT,
    DEFAULT_PROBE_OPTIONS,
    DOMAIN,
)
from .network import parse_mac
from .polling import async_get_polling_settings

_DEVICE_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_NAME): str,
        vol.Required(CONF_HOST): str,
        vol.Optional(CONF_EXPECTED_MAC): str,
    }
)

_PROBE_FIELDS = {
    CONF_ICMP: bool,
    CONF_UDP: bool,
    CONF_DIRECT_ARP: bool,
    CONF_UDP_PORT: vol.All(int, vol.Range(min=1, max=65535)),
    CONF_UDP_INTERVAL: vol.All(int, vol.Range(min=5, max=3600)),
    CONF_ARP_WAIT: vol.All(vol.Coerce(float), vol.Range(min=0.1, max=1.0)),
}

_POLLING_FIELDS = {
    CONF_SCAN_INTERVAL: vol.All(int, vol.Range(min=5, max=300)),
    CONF_HOME_SCAN_INTERVAL: vol.All(int, vol.Range(min=5, max=300)),
    CONF_ARRIVAL_RECHECK_INTERVAL: vol.All(int, vol.Range(min=0, max=299)),
    CONF_HOME_HITS: vol.All(int, vol.Range(min=2, max=10)),
    CONF_HOME_WINDOW: vol.All(int, vol.Range(min=10, max=3600)),
    CONF_AWAY_WINDOW: vol.All(int, vol.Range(min=10, max=3600)),
}


class PhoneConfigFlow(ConfigFlow, domain=DOMAIN):
    """Configure one phone address per entry."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> PhoneOptionsFlow:
        """Provide the probe settings flow for this entry."""
        return PhoneOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add a phone."""
        return await self._async_device_step("user", user_input, None)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the address or name while keeping the same entity."""
        return await self._async_device_step(
            "reconfigure", user_input, self._get_reconfigure_entry()
        )

    def _host_taken(self, host: str, entry: ConfigEntry | None) -> bool:
        return any(
            other.entry_id != (entry.entry_id if entry else None)
            and other.data.get(CONF_HOST) == host
            for other in self.hass.config_entries.async_entries(DOMAIN)
        ) or any(
            progress["flow_id"] != self.flow_id
            for progress in self.hass.config_entries.flow.async_progress_by_handler(
                DOMAIN, match_context={CONF_HOST: host}
            )
        )

    async def _async_device_step(
        self,
        step_id: str,
        user_input: dict[str, Any] | None,
        entry: ConfigEntry | None,
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            data, errors = self._validate_device(user_input)
            if not errors:
                if entry is None:
                    await self.async_set_unique_id(uuid4().hex)
                host = data[CONF_HOST]
                if self._host_taken(host, entry):
                    errors[CONF_HOST] = "already_configured"
                elif entry is not None:
                    return self.async_update_reload_and_abort(
                        entry, title=data[CONF_NAME], data=data
                    )
                else:
                    self.context[CONF_HOST] = host
                    return self.async_create_entry(title=data[CONF_NAME], data=data)

        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                _DEVICE_SCHEMA,
                user_input
                if user_input is not None
                else (entry.data if entry else None),
            ),
            errors=errors,
        )

    def _validate_device(
        self, user_input: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, str]]:
        errors: dict[str, str] = {}
        data = {CONF_NAME: user_input[CONF_NAME].strip()}
        if not data[CONF_NAME]:
            errors[CONF_NAME] = "invalid_name"
        try:
            address = IPv4Address(user_input[CONF_HOST].strip())
            if (
                address.is_multicast
                or address.is_loopback
                or address.is_reserved
                or address.packed[0] == 0
            ):
                raise ValueError("Expected a unicast phone address")
            data[CONF_HOST] = str(address)
        except ValueError:
            errors[CONF_HOST] = "invalid_ipv4"
        if mac := user_input.get(CONF_EXPECTED_MAC, "").strip():
            try:
                data[CONF_EXPECTED_MAC] = parse_mac(mac).hex(":")
            except ValueError:
                errors[CONF_EXPECTED_MAC] = "invalid_mac"
        return data, errors


class PhoneOptionsFlow(OptionsFlowWithReload):
    """Change probe settings without replacing the entry or entity."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Open shared timing settings or this phone's probe settings."""
        return self.async_show_menu(step_id="init", menu_options=["polling", "probe"])

    async def async_step_polling(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit polling and confirmation timing for every phone."""
        polling = await async_get_polling_settings(self.hass)
        errors: dict[str, str] = {}
        if user_input is not None:
            interval = user_input[CONF_SCAN_INTERVAL]
            recheck = user_input[CONF_ARRIVAL_RECHECK_INTERVAL]
            if recheck >= interval:
                errors[CONF_ARRIVAL_RECHECK_INTERVAL] = "arrival_recheck_too_long"
            minimum_span = (recheck or interval) + (
                user_input[CONF_HOME_HITS] - 2
            ) * interval
            if user_input[CONF_HOME_WINDOW] <= minimum_span:
                errors[CONF_HOME_WINDOW] = "home_window_too_short"
            if not errors:
                await polling.async_update(self.hass, user_input)
                return self.async_create_entry(title="", data=None)

        values = polling.values | (user_input or {})
        return self.async_show_form(
            step_id="polling",
            data_schema=vol.Schema(
                {
                    vol.Required(key, default=values[key]): validator
                    for key, validator in _POLLING_FIELDS.items()
                }
            ),
            errors=errors,
        )

    async def async_step_probe(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the probe methods for just this phone."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if not (user_input[CONF_ICMP] or user_input[CONF_UDP]):
                errors["base"] = "no_initial_probe"
            if not errors:
                return self.async_create_entry(
                    title="", data=self.config_entry.options | user_input
                )

        coordinator = getattr(self.config_entry, "runtime_data", None)
        issues = ", ".join(coordinator.issues) if coordinator else ""
        values = DEFAULT_PROBE_OPTIONS | self.config_entry.options | (user_input or {})
        return self.async_show_form(
            step_id="probe",
            data_schema=vol.Schema(
                {
                    vol.Required(key, default=values[key]): validator
                    for key, validator in _PROBE_FIELDS.items()
                }
            ),
            description_placeholders={"probe_issues": issues or "—"},
            errors=errors,
        )
