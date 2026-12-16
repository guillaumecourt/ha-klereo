"""Switch platform for the Klereo integration."""
import logging
from dataclasses import dataclass
from typing import Any

PARALLEL_UPDATES = 0

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.config_entries import ConfigEntry
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    HEATING_ON_MODE,
    HEATING_ON_STATE,
    HEATING_OUTPUT_INDEX,
    OUTPUT_TRANSLATION_KEYS,
    OUTPUT_MODE_MANUAL,
    OUTPUT_STATE_OFF,
    OUTPUT_STATE_ON,
    OUTPUT_SUBDEVICE,
)
from .entity import KlereoEntity
from .api import KlereoApi

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class KlereoSwitchDescription(SwitchEntityDescription):
    """Switch entity description for a Klereo output."""

    output_index: int
    on_mode: int = OUTPUT_MODE_MANUAL
    on_state: int = OUTPUT_STATE_ON
    # On while the output is enabled (mode != 0), not only while it runs:
    # a regulated heater stays on when the pump idles at setpoint.
    on_when_mode_active: bool = False


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Klereo switches."""
    _LOGGER.debug("Setting up Klereo switches for entry: %s", entry.entry_id)
    coordinator = entry.runtime_data
    api = coordinator.api

    if not coordinator.data:
        _LOGGER.warning("No data for switches.")
        return

    switches = []
    for device in coordinator.data:
        device_id = device.get("idSystem")
        if not device_id:
            continue

        for output in device.get("outs", []):
            output_index = output.get("index")
            if output_index is not None:
                extra = {}
                if output_index == HEATING_OUTPUT_INDEX:
                    extra = {
                        "on_mode": HEATING_ON_MODE,
                        "on_state": HEATING_ON_STATE,
                        "on_when_mode_active": True,
                    }
                description = KlereoSwitchDescription(
                    key=f"switch_out{output_index}",
                    translation_key=OUTPUT_TRANSLATION_KEYS.get(output_index, f"output_{output_index}"),
                    output_index=output_index,
                    **extra,
                )
                switches.append(KlereoOutputSwitch(coordinator, api, device, description))

    if switches:
        async_add_entities(switches)
        _LOGGER.info("Adding %d Klereo switches", len(switches))
    else:
        _LOGGER.info("No Klereo switches to add.")


class KlereoOutputSwitch(KlereoEntity, SwitchEntity):
    """Switch for a Klereo output."""

    entity_description: KlereoSwitchDescription

    def __init__(self, coordinator, api: KlereoApi, device: dict, description: KlereoSwitchDescription) -> None:
        super().__init__(coordinator, device)
        self.api = api
        self.entity_description = description
        self._output_index = description.output_index
        self._subdevice = OUTPUT_SUBDEVICE.get(description.output_index)
        self._attr_unique_id = f"{self._device_id}_switch_out{description.output_index}"

        self._update_state()

    @property
    def is_on(self) -> bool | None:
        return self._attr_is_on

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on the output."""
        _LOGGER.info("Turning on output %d", self._output_index)
        await self._async_send_command(
            lambda: self.api.async_set_output_mode_and_state(
                output_index=self._output_index,
                mode=self.entity_description.on_mode,
                state=self.entity_description.on_state,
            ),
            {"_attr_is_on": True},
            HomeAssistantError(
                translation_domain="klereo",
                translation_key="set_output_failed",
                translation_placeholders={"output": str(self._output_index)},
            ),
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the output."""
        _LOGGER.info("Turning off output %d", self._output_index)
        await self._async_send_command(
            lambda: self.api.async_set_output_mode_and_state(
                output_index=self._output_index,
                mode=OUTPUT_MODE_MANUAL,
                state=OUTPUT_STATE_OFF,
            ),
            {"_attr_is_on": False},
            HomeAssistantError(
                translation_domain="klereo",
                translation_key="set_output_failed",
                translation_placeholders={"output": str(self._output_index)},
            ),
        )

    def _update_state(self) -> None:
        """Determine on/off state from output status (and mode, if configured)."""
        self._attr_is_on = self._output_is_on(self._output_index)
        if self._attr_is_on is False and self.entity_description.on_when_mode_active:
            output_data = self._get_output_data(self._output_index) or {}
            try:
                self._attr_is_on = int(output_data.get("mode", 0)) != OUTPUT_MODE_MANUAL
            except (ValueError, TypeError):
                pass
