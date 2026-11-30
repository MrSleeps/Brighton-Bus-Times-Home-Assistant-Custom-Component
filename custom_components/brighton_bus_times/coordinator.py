"""Data update coordinator for Brighton Bus Times."""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import BusTimesApiClient, BusTimesApiError
from .const import CONF_SCAN_INTERVAL, CONF_STOP_IDS, DEFAULT_SCAN_INTERVAL, DOMAIN

_LOGGER = logging.getLogger(__name__)


class BusTimesDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Fetch all stops together to minimise requests."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: BusTimesApiClient,
    ) -> None:
        self.entry = entry
        self.client = client
        self._announcement_store = Store(hass, 1, f"{DOMAIN}.acknowledged_announcements.{entry.entry_id}")
        self._acknowledged: set[str] | None = None
        self._displayed: set[str] = set()
        entry.async_on_unload(persistent_notification.async_register_callback(hass, self._notification_updated))
        scan_interval = entry.options.get(
            CONF_SCAN_INTERVAL,
            entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
        )
        super().__init__(
            hass,
            logger=_LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=scan_interval),
        )

    @property
    def stop_ids(self) -> list[str]:
        """Return currently configured stop IDs."""
        return self.entry.options.get(CONF_STOP_IDS, self.entry.data[CONF_STOP_IDS])

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            payload = await self.client.async_get_departures(self.stop_ids)
        except BusTimesApiError as err:
            raise UpdateFailed("Unable to update bus departures") from err
        try:
            await self._async_announcements(payload.get("announcements"))
        except Exception:
            _LOGGER.exception("Unable to process Brighton Bus Times announcements")
        return payload

    async def _async_announcements(self, notices: Any) -> None:
        """Restore active notices unless explicitly dismissed."""
        if not isinstance(notices, list):
            return
        if self._acknowledged is None:
            stored = await self._announcement_store.async_load()
            self._acknowledged = set(stored.get("acknowledged", [])) if isinstance(stored, dict) else set()
        for notice in notices:
            if not isinstance(notice, dict):
                continue
            notice_id = notice.get("id")
            title = notice.get("title")
            message = notice.get("message")
            if not isinstance(notice_id, str) or not notice_id.isascii() or not notice_id.isdecimal() or len(notice_id) > 20:
                continue
            if not isinstance(title, str) or not isinstance(message, str) or not title.strip() or not message.strip():
                continue
            if notice_id in self._acknowledged or notice_id in self._displayed:
                continue
            severity = {"warning": "Warning", "maintenance": "Maintenance"}.get(notice.get("severity") if isinstance(notice.get("severity"), str) else "", "Information")
            persistent_notification.async_create(
                self.hass,
                message=f"**{severity}: {title[:150]}**\n\n{message[:4000]}",
                title="Brighton Bus Times",
                notification_id=f"{DOMAIN}_{self.entry.entry_id}_{notice_id}",
            )
            self._displayed.add(notice_id)

    @callback
    def _notification_updated(self, update_type: Any, notifications: dict) -> None:
        """Persist explicit removals of our notifications."""
        if update_type != persistent_notification.UpdateType.REMOVED or self._acknowledged is None:
            return
        prefix = f"{DOMAIN}_{self.entry.entry_id}_"
        changed = False
        for notification_id in notifications:
            if not notification_id.startswith(prefix):
                continue
            notice_id = notification_id[len(prefix):]
            if notice_id not in self._displayed:
                continue
            self._displayed.discard(notice_id)
            self._acknowledged.add(notice_id)
            changed = True
        if changed:
            self._announcement_store.async_delay_save(
                lambda: {"acknowledged": sorted(self._acknowledged or set())}, 0
            )
