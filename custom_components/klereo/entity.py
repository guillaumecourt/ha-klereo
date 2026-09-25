"""Base entity for the Klereo integration."""
import logging
from typing import Any, Dict, Optional

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, KLEREO_SUBDEVICES

_LOGGER = logging.getLogger(__name__)


class KlereoEntity(CoordinatorEntity):
    """Base class for Klereo entities."""

    _attr_has_entity_name = True
    _subdevice: str | None = None

    def __init__(self, coordinator, device: dict) -> None:
        super().__init__(coordinator)
        self._device = device
        self._device_id = device.get("idSystem")
        self._pool_nickname = device.get("poolNickname", f"Klereo Device {self._device_id}")

    @property
    def device_info(self) -> DeviceInfo:
        """Return device info, routing to a sub-device when configured."""
        desc = getattr(self, "entity_description", None)
        subdev = getattr(desc, "subdevice", None) or self._subdevice
        if not subdev or subdev not in KLEREO_SUBDEVICES:
            return DeviceInfo(
                identifiers={(DOMAIN, self._device_id)},
                name=self._pool_nickname,
                manufacturer="Klereo",
            )
        config = KLEREO_SUBDEVICES[subdev]
        return DeviceInfo(
            identifiers={(DOMAIN, f"{self._device_id}_{subdev}")},
            name=f"{self._pool_nickname} — {config['name']}",
            manufacturer="Klereo",
            model=config["model"],
            via_device=(DOMAIN, self._device_id),
        )

    def _get_device_data(self) -> Optional[dict]:
        """Find this device in the coordinator data."""
        if not self.coordinator.data:
            return None
        return next(
            (d for d in self.coordinator.data if d.get("idSystem") == self._device_id),
            None,
        )

    def _get_output_data(self, index: int) -> Optional[dict]:
        """Find an output by index in the device data."""
        device_data = self._get_device_data()
        if not device_data:
            return None
        return next(
            (o for o in device_data.get("outs", []) if o.get("index") == index),
            None,
        )

    def _get_params(self) -> Dict[str, Any]:
        """Get merged params + ExtraParams dict from device data."""
        device_data = self._get_device_data()
        if not device_data:
            return {}
        params = {}
        if isinstance(device_data.get("params"), dict):
            params.update(device_data["params"])
        if isinstance(device_data.get("ExtraParams"), dict):
            params.update(device_data["ExtraParams"])
        return params

    def _output_is_on(self, output_index: int) -> bool | None:
        """Determine on/off state from output status. Shared by switch and binary_sensor."""
        output_data = self._get_output_data(output_index)
        if output_data is None:
            return None
        status = output_data.get("status")
        if status is not None:
            try:
                return int(status) != 0
            except (ValueError, TypeError):
                return None
        return None
