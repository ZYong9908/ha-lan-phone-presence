"""The restorable observation sensor for each phone."""

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import PresenceEntry
from .const import (
    ATTR_CONFIRMATION_EVIDENCE,
    ATTR_CONFIRMED_AT,
    ATTR_CONFIRMED_STATE,
    ATTR_PENDING_REASON,
    DOMAIN,
)
from .coordinator import PresenceCoordinator
from .models import Evidence, Presence


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PresenceEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Expose a single presence observation for this config entry."""
    async_add_entities([PhonePresenceSensor(entry)])


class PhonePresenceSensor(
    CoordinatorEntity[PresenceCoordinator], RestoreEntity, SensorEntity
):
    """Publish changes to the confirmed or pending observation."""

    _attr_has_entity_name = True
    _attr_translation_key = "presence_observation"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [state.value for state in Presence]

    def __init__(self, entry: PresenceEntry) -> None:
        super().__init__(entry.runtime_data)
        self._entry = entry
        unique_id = entry.unique_id or entry.entry_id
        self._attr_unique_id = unique_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, unique_id)},
            name=entry.data[CONF_NAME],
        )

    async def async_added_to_hass(self) -> None:
        """Restore this entity's confirmed state before polling starts."""
        if last := await self.async_get_last_state():
            confirmed = last.attributes.get(ATTR_CONFIRMED_STATE)
            if confirmed is None:
                confirmed = (
                    Presence.HOME if last.state == Presence.PENDING_AWAY else last.state
                )
            if confirmed in (Presence.HOME, Presence.AWAY):
                evidence = last.attributes.get(ATTR_CONFIRMATION_EVIDENCE)
                self.coordinator.async_restore(
                    Presence(confirmed),
                    last.attributes.get(ATTR_CONFIRMED_AT),
                    Evidence(evidence) if evidence in Evidence else None,
                )
        self.coordinator.async_restore(None, None, None)
        await super().async_added_to_hass()
        self._entry.async_create_background_task(
            self.hass,
            self.coordinator.async_refresh(),
            "LAN Phone Presence initial refresh",
        )

    @property
    def native_value(self) -> str:
        """Return the observation state written to Home Assistant."""
        return self.coordinator.data.state.value

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        """Publish only the attributes that belong to the current decision."""
        data = self.coordinator.data
        return {
            key: value
            for key, value in (
                (ATTR_CONFIRMED_STATE, data.confirmed_state),
                (ATTR_CONFIRMED_AT, data.confirmed_at),
                (ATTR_CONFIRMATION_EVIDENCE, data.confirmation_evidence),
                (ATTR_PENDING_REASON, data.pending_reason),
            )
            if value is not None
        }
