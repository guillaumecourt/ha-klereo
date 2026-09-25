"""Number platform for the Klereo integration."""
import logging
from dataclasses import dataclass
from typing import Any

PARALLEL_UPDATES = 0

from homeassistant.components.number import NumberEntity, NumberEntityDescription, NumberMode
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.config_entries import ConfigEntry
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    SETPOINT_DEFINITIONS,
    SETPOINT_DISABLED_THRESHOLD,
    CONTAINER_TRACKING,
    OUTPUT_MODE_MANUAL,
    SUBDEVICE_FILTRATION,
)
from .entity import KlereoEntity
from .api import KlereoApi

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class KlereoSetpointDescription(NumberEntityDescription):
    """Number entity description for a Klereo setpoint."""

    param_key: str
    subdevice: str | None = None


SETPOINT_DESCRIPTIONS: tuple[KlereoSetpointDescription, ...] = tuple(
    KlereoSetpointDescription(
        key=sdef["id_key"],
        translation_key=sdef["id_key"],
        param_key=param_key,
        native_unit_of_measurement=sdef.get("unit"),
        native_min_value=sdef.get("min", 0),
        native_max_value=sdef.get("max", 100),
        native_step=sdef.get("step", 1),
        subdevice=sdef.get("subdevice"),
    )
    for param_key, sdef in SETPOINT_DEFINITIONS.items()
)


@dataclass(frozen=True, kw_only=True)
class KlereoCapacityDescription(NumberEntityDescription):
    """Number entity description for a Klereo container capacity."""

    capacity_option: str
    capacity_default: float
    subdevice: str | None = None


CAPACITY_DESCRIPTIONS: tuple[KlereoCapacityDescription, ...] = tuple(
    KlereoCapacityDescription(
        key=f"capacity_{ct_key}",
        translation_key=f"capacity_{ct_key}",
        entity_category=EntityCategory.CONFIG,
        capacity_option=ct_def["capacity_option"],
        capacity_default=ct_def["capacity_default"],
        native_unit_of_measurement="L",
        native_min_value=ct_def.get("capacity_min", 1.0),
        native_max_value=ct_def.get("capacity_max", 200.0),
        native_step=ct_def.get("capacity_step", 0.5),
        subdevice=ct_def.get("subdevice"),
    )
    for ct_key, ct_def in CONTAINER_TRACKING.items()
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Klereo number entities."""
    _LOGGER.debug("Setting up Klereo numbers for entry: %s", entry.entry_id)
    coordinator = entry.runtime_data
    api = coordinator.api

    if not coordinator.data:
        _LOGGER.warning("No data for numbers.")
        return

    numbers = []
    for device in coordinator.data:
        device_id = device.get("idSystem")
        if not device_id:
            continue

        params = device.get("params", {})
        if not isinstance(params, dict):
            continue

        # Setpoint numbers
        for desc in SETPOINT_DESCRIPTIONS:
            if desc.param_key in params:
                numbers.append(KlereoSetpointNumber(coordinator, api, device, desc))

        # Container capacity numbers
        for desc in CAPACITY_DESCRIPTIONS:
            numbers.append(KlereoContainerCapacityNumber(coordinator, device, desc))

        # Variable speed pump
        pump_max_speed = params.get("PumpMaxSpeed")
        if pump_max_speed is not None:
            try:
                max_speed = int(float(pump_max_speed))
                if max_speed > 1:
                    numbers.append(KlereoPumpSpeedNumber(coordinator, api, device, max_speed))
            except (ValueError, TypeError):
                pass

    if numbers:
        async_add_entities(numbers)
        _LOGGER.info("Adding %d Klereo number entities", len(numbers))
    else:
        _LOGGER.info("No Klereo number entities to add.")


class KlereoSetpointNumber(KlereoEntity, NumberEntity):
    """Setpoint number entity driven by SETPOINT_DESCRIPTIONS."""

    _attr_mode = NumberMode.BOX
    entity_description: KlereoSetpointDescription

    def __init__(self, coordinator, api: KlereoApi, device: dict, description: KlereoSetpointDescription) -> None:
        super().__init__(coordinator, device)
        self.api = api
        self.entity_description = description
        self._param_key = description.param_key
        self._attr_unique_id = f"{self._device_id}_{description.key}"

        self._update_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._update_state()
        self.async_write_ha_state()

    def _update_state(self) -> None:
        params = self._get_params()
        raw = params.get(self._param_key)
        if raw is not None:
            try:
                value = float(raw)
                if value <= SETPOINT_DISABLED_THRESHOLD:
                    self._attr_native_value = None
                else:
                    self._attr_native_value = round(value, 1)
            except (ValueError, TypeError):
                self._attr_native_value = None
        else:
            self._attr_native_value = None

    async def async_set_native_value(self, value: float) -> None:
        """Set the setpoint value via API."""
        _LOGGER.info("Setting %s to %s", self._param_key, value)
        success = await self.api.async_set_param(self._param_key, value)
        if success:
            await self.coordinator.async_request_refresh()
        else:
            raise HomeAssistantError(
                translation_domain="klereo",
                translation_key="set_value_failed",
                translation_placeholders={"param": self._param_key, "value": str(value)},
                )


class KlereoPumpSpeedNumber(KlereoEntity, NumberEntity):
    """Variable speed pump control."""

    _attr_mode = NumberMode.SLIDER
    _attr_native_value: float | None = None
    entity_description: NumberEntityDescription

    def __init__(self, coordinator, api: KlereoApi, device: dict, max_speed: int) -> None:
        super().__init__(coordinator, device)
        self.api = api
        self._max_speed = max_speed
        # Find filtration output index (default 1)
        self._filtration_index = 1
        self._subdevice = SUBDEVICE_FILTRATION
        self.entity_description = NumberEntityDescription(
            key="pump_speed",
            translation_key="pump_speed",
            native_min_value=0,
            native_max_value=max_speed,
            native_step=1,
        )
        self._attr_unique_id = f"{self._device_id}_pump_speed"

        self._update_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._update_state()
        self.async_write_ha_state()

    def _update_state(self) -> None:
        output_data = self._get_output_data(self._filtration_index)
        if output_data is not None:
            status = output_data.get("status")
            if status is not None:
                try:
                    self._attr_native_value = float(int(status))
                except (ValueError, TypeError):
                    self._attr_native_value = None
            else:
                self._attr_native_value = None
        else:
            self._attr_native_value = None

    async def async_set_native_value(self, value: float) -> None:
        """Set pump speed via SetOut."""
        speed = int(value)
        _LOGGER.info("Setting pump speed to %d", speed)
        success = await self.api.async_set_output_mode_and_state(
            output_index=self._filtration_index,
            mode=OUTPUT_MODE_MANUAL,
            state=speed,
        )
        if success:
            await self.coordinator.async_request_refresh()
        else:
            raise HomeAssistantError(
                translation_domain="klereo",
                translation_key="set_value_failed",
                translation_placeholders={"param": "pump_speed", "value": str(speed)},
                )


class KlereoContainerCapacityNumber(KlereoEntity, NumberEntity):
    """Container capacity number entity stored in config entry options."""

    _attr_mode = NumberMode.BOX
    entity_description: KlereoCapacityDescription

    def __init__(self, coordinator, device: dict, description: KlereoCapacityDescription) -> None:
        super().__init__(coordinator, device)
        self.entity_description = description
        self._capacity_option = description.capacity_option
        self._capacity_default = description.capacity_default
        self._attr_unique_id = f"{self._device_id}_{description.key}"

        self._update_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._update_state()
        self.async_write_ha_state()

    def _update_state(self) -> None:
        entry = self.coordinator.config_entry
        raw = entry.options.get(self._capacity_option)
        if raw is not None:
            try:
                self._attr_native_value = float(raw)
            except (ValueError, TypeError):
                self._attr_native_value = self._capacity_default
        else:
            self._attr_native_value = self._capacity_default

    async def async_set_native_value(self, value: float) -> None:
        """Set capacity in config entry options."""
        entry = self.coordinator.config_entry
        new_options = {**entry.options, self._capacity_option: value}
        self.hass.config_entries.async_update_entry(entry, options=new_options)
        self._attr_native_value = value
        self.async_write_ha_state()
