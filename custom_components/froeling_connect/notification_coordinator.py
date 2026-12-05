"""Froeling Connect notification coordinator."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from froeling import Froeling
from froeling.datamodels import NotificationOverview
from froeling.exceptions import AuthenticationError, NetworkError, ParsingError
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import DOMAIN, LOGGER

PROBLEM_TYPES: frozenset[str] = frozenset({"WARNING", "ERROR", "ALARM"})
STATE_MAX_LENGTH = 255

_DATE_MIN = datetime.min.replace(tzinfo=UTC)


def _utc_date(n: NotificationOverview) -> datetime | None:
    """Return the notification date as aware UTC datetime (naive is taken as UTC)."""
    return dt_util.as_utc(n.date) if n.date is not None else None


def _sort_key(n: NotificationOverview) -> tuple[bool, datetime, int]:
    """Return the sort key used to order notifications by age."""
    date = _utc_date(n)
    return (date is not None, date or _DATE_MIN, n.id or 0)


def is_problem(n: NotificationOverview) -> bool:
    """Return True if the notification is a warning, error or alarm."""
    return n.type is not None and n.type.upper() in PROBLEM_TYPES


def latest(notes: Iterable[NotificationOverview]) -> NotificationOverview | None:
    """Return the newest notification, or None if there is none."""
    return max(notes, key=_sort_key, default=None)


def notification_attributes(n: NotificationOverview) -> dict[str, Any]:
    """Return the attributes exposed for a notification."""
    return {
        "notification_id": n.id,
        "code": n.error_id,
        "severity": n.type.lower() if n.type else None,
        "timestamp": n.date.isoformat() if n.date else None,
        "unread": n.unread,
        "message": n.subject,
    }


def facility_device_info(fid: int) -> DeviceInfo:
    """Return DeviceInfo linking an entity to the facility device."""
    return DeviceInfo(identifiers={(DOMAIN, "facility", fid)})  # type: ignore[arg-type]


@dataclass(frozen=True)
class FroelingNotificationData:
    """Data Type of FroelingNotificationCoordinator's data."""

    generation: int
    """Increments on every successful refresh."""
    by_facility: dict[int, list[NotificationOverview]]
    """All assigned notifications per facility, sorted newest first."""
    new_by_facility: dict[int, list[NotificationOverview]]
    """Notifications new since the previous refresh, sorted oldest first."""


class FroelingNotificationCoordinator(DataUpdateCoordinator[FroelingNotificationData]):
    """Froeling Connect notification update coordinator."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        client: Froeling,
        facility_ids: list[int],
    ) -> None:
        """Initialize the notification coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN} notifications",
            update_interval=timedelta(minutes=5),
        )
        self.froeling = client
        self.facility_ids = list(facility_ids)
        # IDs already known. None until the first successful refresh, which only
        # seeds the set. The set only grows, so a notification that is missing
        # from one response does not fire again when it reappears.
        self._seen_ids: set[int] | None = None
        # Notifications newer than this are reported as new even by the seeding
        # refresh, so nothing is lost if the first fetch(es) after setup fail.
        self._started_at = dt_util.utcnow()
        self._generation = 0
        self._dropped_ids: set[int] = set()

    def _facility_for(self, n: NotificationOverview) -> int | None:
        """Return the facility a notification belongs to, or None to drop it."""
        if n.facility_id in self.facility_ids:
            return n.facility_id
        if n.facility_id is None and len(self.facility_ids) == 1:
            return self.facility_ids[0]
        return None

    def _is_new(self, n: NotificationOverview) -> bool:
        """Return True if the notification has to be reported as new."""
        if self._seen_ids is not None:
            return n.id not in self._seen_ids
        # Seeding refresh: only notifications created after setup are new.
        date = _utc_date(n)
        return date is not None and date > self._started_at

    async def _async_update_data(self) -> FroelingNotificationData:
        """Fetch notifications from Froeling API."""
        try:
            async with asyncio.timeout(10):
                notifications = await self.froeling.get_notifications()
        except AuthenticationError as e:
            raise ConfigEntryAuthFailed from e
        except (NetworkError, ParsingError) as e:
            raise UpdateFailed(repr(e)) from e
        except TimeoutError as e:
            raise UpdateFailed("Timeout fetching notifications") from e

        by_facility: dict[int, list[NotificationOverview]] = {
            fid: [] for fid in self.facility_ids
        }
        current_ids: set[int] = set()
        assigned_ids: set[int] = set()
        for n in notifications:
            if n.id is None:
                continue
            current_ids.add(n.id)
            fid = self._facility_for(n)
            if fid is None:
                if n.id not in self._dropped_ids:
                    self._dropped_ids.add(n.id)
                    LOGGER.debug(
                        "Ignoring notification %s for unknown facility %s",
                        n.id,
                        n.facility_id,
                    )
                continue
            if n.id in assigned_ids:
                continue
            assigned_ids.add(n.id)
            by_facility[fid].append(n)

        new_by_facility: dict[int, list[NotificationOverview]] = {
            fid: [] for fid in self.facility_ids
        }
        for fid, notes in by_facility.items():
            notes.sort(key=_sort_key, reverse=True)
            new_by_facility[fid] = sorted(
                (n for n in notes if self._is_new(n)), key=_sort_key
            )

        self._seen_ids = (self._seen_ids or set()) | current_ids
        self._generation += 1

        return FroelingNotificationData(
            generation=self._generation,
            by_facility=by_facility,
            new_by_facility=new_by_facility,
        )
