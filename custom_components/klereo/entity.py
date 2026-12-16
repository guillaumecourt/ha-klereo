"""Base entity for the Klereo integration."""
import asyncio
import logging
from typing import Any, Awaitable, Callable, Dict, Optional

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import KlereoCommandResult
from .const import COMMAND_FALLBACK_DELAY, COMMAND_STATUS_DONE, DOMAIN, KLEREO_SUBDEVICES

_LOGGER = logging.getLogger(__name__)


class KlereoEntity(CoordinatorEntity):
    """Base class for Klereo entities."""

    _attr_has_entity_name = True
    _subdevice: str | None = None
    # True between an accepted write and the pool confirming it: coordinator
    # updates in that window still carry the old value and must not revert
    # the optimistic state.
    _command_pending: bool = False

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

    @callback
    def _handle_coordinator_update(self) -> None:
        if not self._command_pending:
            self._update_state()
        self.async_write_ha_state()

    def _update_state(self) -> None:
        """Refresh cached attributes from coordinator data. Overridden by platforms."""

    async def _async_send_command(
        self,
        send: Callable[[], Awaitable[KlereoCommandResult]],
        optimistic: Dict[str, Any],
        error: HomeAssistantError,
    ) -> None:
        """Send a write, show its result at once, confirm it in the background.

        Klereo queues writes: the pool applies them later, so an immediate
        refresh would read the old value back. The service call returns as soon
        as the API accepts the command; WaitCommand runs as a background task.
        """
        result = await send()
        if not result:
            raise error
        for attr, value in optimistic.items():
            setattr(self, attr, value)
        self._command_pending = True
        self.async_write_ha_state()
        self.coordinator.config_entry.async_create_background_task(
            self.hass,
            self._async_confirm_command(result.cmd_id),
            name=f"klereo_confirm_{self.entity_id}",
        )

    async def _async_confirm_command(self, cmd_id: int | None) -> None:
        """Wait for the pool to apply a command, then re-read the real state."""
        try:
            await self._async_await_command(cmd_id)
        finally:
            self._command_pending = False
            await self.coordinator.async_request_refresh()
            self._update_state()
            self.async_write_ha_state()

    async def _async_await_command(self, cmd_id: int | None) -> int | None:
        """Block until the pool reports on a command; notify if it did not apply it.

        Without a cmd_id there is nothing to wait on: sleep a fixed delay instead.
        """
        if cmd_id is None:
            await asyncio.sleep(COMMAND_FALLBACK_DELAY)
            return None
        status = await self.coordinator.api.async_wait_command(cmd_id)
        if status != COMMAND_STATUS_DONE:
            _LOGGER.warning(
                "Klereo did not confirm command %s for %s (status=%s)",
                cmd_id, self.entity_id, status,
            )
            await self.coordinator._notify(
                "create",
                {
                    "title": "Klereo - Commande non confirmee",
                    "message": (
                        f"Le bassin n'a pas confirme la modification de {self.name or self.entity_id} "
                        f"(statut {status}). La valeur affichee est celle relue sur Klereo."
                    ),
                    "notification_id": f"klereo_command_{self.entity_id}",
                },
            )
        return status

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
