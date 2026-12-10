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
    CONF_AWAY_WINDOW,
    CONF_DIRECT_ARP,
    CONF_EXPECTED_MAC,
    CONF_HOME_HITS,
    CONF_HOME_WINDOW,
    CONF_ICMP,
    CONF_SCAN_INTERVAL,
    CONF_UDP,
    CONF_UDP_INTERVAL,
    CONF_UDP_PORT,
    DEFAULT_OPTIONS,
    DOMAIN,
)
from .models import Issue
from .network import LinuxNetwork, ProbeError, parse_mac

_DEVICE_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_NAME): str,
        vol.Required(CONF_HOST): str,
        vol.Optional(CONF_EXPECTED_MAC): str,
    }
)

_OPTION_FIELDS = {
    CONF_ICMP: bool,
    CONF_UDP: bool,
    CONF_DIRECT_ARP: bool,
    CONF_UDP_PORT: vol.All(int, vol.Range(min=1, max=65535)),
    CONF_SCAN_INTERVAL: vol.All(int, vol.Range(min=5, max=300)),
    CONF_HOME_HITS: vol.All(int, vol.Range(min=2, max=10)),
    CONF_HOME_WINDOW: vol.All(int, vol.Range(min=10, max=3600)),
    CONF_AWAY_WINDOW: vol.All(int, vol.Range(min=10, max=3600)),
    CONF_UDP_INTERVAL: vol.All(int, vol.Range(min=5, max=3600)),
    CONF_ARP_WAIT: vol.All(vol.Coerce(float), vol.Range(min=0.1, max=1.0)),
}


class PhoneConfigFlow(ConfigFlow, domain=DOMAIN):
    """Configure one on-link IPv4 address per entry."""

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
            data, errors = await self._async_validate_device(user_input, entry)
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

    async def _async_validate_device(
        self, user_input: dict[str, Any], entry: ConfigEntry | None
    ) -> tuple[dict[str, Any], dict[str, str]]:
        errors: dict[str, str] = {}
        data = {CONF_NAME: user_input[CONF_NAME].strip()}
        if not data[CONF_NAME]:
            errors[CONF_NAME] = "invalid_name"
        target = None
        try:
            address = IPv4Address(user_input[CONF_HOST].strip())
            if (
                address.is_multicast
                or address.is_loopback
                or address.is_reserved
                or address.packed[0] == 0
            ):
                raise ValueError("Expected a unicast phone address")
            target = address
            data[CONF_HOST] = str(target)
            if self._host_taken(str(target), entry):
                errors[CONF_HOST] = "already_configured"
        except ValueError:
            errors[CONF_HOST] = "invalid_ipv4"
        if mac := user_input.get(CONF_EXPECTED_MAC, "").strip():
            try:
                data[CONF_EXPECTED_MAC] = parse_mac(mac).hex(":")
            except ValueError:
                errors[CONF_EXPECTED_MAC] = "invalid_mac"
        if not errors and target is not None:
            network = await self.hass.async_add_executor_job(LinuxNetwork)
            try:
                await network.route(target)
            except ProbeError as err:
                field = (
                    CONF_HOST
                    if err.issue in (Issue.NOT_ON_LINK, Issue.NOT_ETHERNET)
                    else "base"
                )
                errors[field] = err.issue.value
        return data, errors


class PhoneOptionsFlow(OptionsFlowWithReload):
    """Change probe settings without replacing the entry or entity."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show and validate the current probe settings."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if not (user_input[CONF_ICMP] or user_input[CONF_UDP]):
                errors["base"] = "no_initial_probe"
            if (
                user_input[CONF_HOME_WINDOW]
                <= (user_input[CONF_HOME_HITS] - 1) * user_input[CONF_SCAN_INTERVAL]
            ):
                errors[CONF_HOME_WINDOW] = "home_window_too_short"
            if not errors:
                return self.async_create_entry(title="", data=user_input)

        coordinator = getattr(self.config_entry, "runtime_data", None)
        issues = ", ".join(coordinator.issues) if coordinator else ""
        values = DEFAULT_OPTIONS | self.config_entry.options
        if user_input is not None:
            values.update(user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(key, default=values[key]): validator
                    for key, validator in _OPTION_FIELDS.items()
                }
            ),
            description_placeholders={"probe_issues": issues or "—"},
            errors=errors,
        )
