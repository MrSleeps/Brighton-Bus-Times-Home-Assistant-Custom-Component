"""Data update coordinator for Brighton Bus Times."""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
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
        self._announcement_store = Store(hass, 1, f"{DOMAIN}.announcements.{entry.entry_id}")
        self._seen_announcements: set[str] | None = None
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
        """Deliver each notice once, even across restarts and dismissals."""
        if not isinstance(notices, list) or not notices:
            return
        if self._seen_announcements is None:
            stored = await self._announcement_store.async_load()
            self._seen_announcements = set(stored.get("seen", [])) if isinstance(stored, dict) else set()
        changed = False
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
            if notice_id in self._seen_announcements:
                continue
            severity = {"warning": "Warning", "maintenance": "Maintenance"}.get(notice.get("severity") if isinstance(notice.get("severity"), str) else "", "Information")
            persistent_notification.async_create(
                self.hass,
                message=f"**{severity}: {title[:150]}**\n\n{message[:4000]}",
                title="Brighton Bus Times",
                notification_id=f"{DOMAIN}_{self.entry.entry_id}_{notice_id}",
            )
            self._seen_announcements.add(notice_id)
            changed = True
        if changed:
            await self._announcement_store.async_save({"seen": sorted(self._seen_announcements)})
