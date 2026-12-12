"""Froeling Connect notification coordinator."""

from __future__ import annotations

import asyncio
import re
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

# Details (body text) are only fetched for the recent notifications per facility
# and for new notifications, at most this many per refresh and within this time.
MAX_DETAIL_FETCHES = 5
DETAIL_TIMEOUT = 15

# Number of notifications listed in the "recent_notifications" attribute.
RECENT_NOTIFICATIONS = 5

_DESCRIPTION_RE = re.compile(
    r"(?:Beschreibung|Description):\s*(.*?)\s+(?:Datum|Date):", re.DOTALL
)

_DATE_MIN = datetime.min.replace(tzinfo=UTC)


def _utc_date(n: NotificationOverview) -> datetime | None:
    """Return the notification date as aware UTC datetime (naive is taken as UTC)."""
    return dt_util.as_utc(n.date) if n.date is not None else None


def _sort_key(n: NotificationOverview) -> tuple[bool, datetime, int]:
    """Return the sort key used to order notifications by age."""
    date = _utc_date(n)
    return (date is not None, date or _DATE_MIN, n.id or 0)


def is_connection_lost(n: NotificationOverview) -> bool:
    """Return True for "boiler lost connection to the Connect server" notifications.

    These are errors without error id (checked against real data: all 155 code-less
    errors of a 4-year history were connection losses). Fröling never reports the
    reconnect, and they occur almost nightly, so they are not treated as problems.
    """
    return n.error_id is None and n.type is not None and n.type.upper() == "ERROR"


def is_problem(n: NotificationOverview) -> bool:
    """Return True if the notification is a warning, error or alarm (no connection loss)."""
    return (
        n.type is not None
        and n.type.upper() in PROBLEM_TYPES
        and not is_connection_lost(n)
    )


def latest(notes: Iterable[NotificationOverview]) -> NotificationOverview | None:
    """Return the newest notification, or None if there is none."""
    return max(notes, key=_sort_key, default=None)


def latest_shown(notes: Iterable[NotificationOverview]) -> NotificationOverview | None:
    """Return the newest notification that is not a connection loss."""
    return latest(n for n in notes if not is_connection_lost(n))


def latest_problem(
    notes: Iterable[NotificationOverview],
) -> NotificationOverview | None:
    """Return the newest warning, error or alarm (no connection loss)."""
    return latest(n for n in notes if is_problem(n))


def recent_shown(
    notes: Iterable[NotificationOverview], limit: int = RECENT_NOTIFICATIONS
) -> list[NotificationOverview]:
    """Return the newest notifications that are no connection loss, newest first."""
    shown = [n for n in notes if not is_connection_lost(n)]
    return sorted(shown, key=_sort_key, reverse=True)[:limit]


def parse_description(body: str | None) -> str | None:
    """Return the description text of a notification body, or None."""
    if not body:
        return None
    match = _DESCRIPTION_RE.search(body)
    if match is None:
        return None
    text = " ".join(match.group(1).split())
    return text or None


def solution_list(details: Any) -> list[dict[str, str | None]]:
    """Return the causes and solutions of notification details as plain dicts.

    Fröling sends several pairs per error code, e.g. "Die Aschebox ist voll" /
    "Bitte den Aschebehälter entleeren". Empty texts become None, entries
    without any text are skipped.
    """
    result: list[dict[str, str | None]] = []
    for item in getattr(details, "error_solutions", None) or []:
        reason = " ".join(str(item.error_reason or "").split()) or None
        solution = " ".join(str(item.error_solution or "").split()) or None
        if reason or solution:
            result.append({"reason": reason, "solution": solution})
    return result


def recent_notifications(
    notes: list[NotificationOverview],
    bodies: dict[int, str],
    solutions: dict[int, list[dict[str, str | None]]] | None = None,
) -> list[dict[str, Any]]:
    """Return the recent notifications (no connection losses) as attribute list.

    The description is taken from the notification's own body. While that is not
    fetched yet, the description of another notification with the same error
    code is used (it is the same text for every occurrence of a code).
    """
    by_code: dict[int, str] = {}
    for n in sorted(notes, key=_sort_key):  # oldest first: newest text wins
        text = parse_description(bodies.get(n.id)) if n.id is not None else None
        if n.error_id is not None and text is not None:
            by_code[n.error_id] = text
    result: list[dict[str, Any]] = []
    for n in recent_shown(notes):
        description = parse_description(bodies.get(n.id)) if n.id is not None else None
        if description is None and n.error_id is not None:
            description = by_code.get(n.error_id)
        result.append(
            {
                "id": n.id,
                "timestamp": n.date.isoformat() if n.date else None,
                "severity": n.type.lower() if n.type else None,
                "code": n.error_id,
                "subject": n.subject,
                "description": description,
                "solutions": (solutions or {}).get(n.id, []),
                "unread": n.unread,
            }
        )
    return result


def notification_text(n: NotificationOverview, bodies: dict[int, str]) -> str | None:
    """Return the body of a notification, falling back to its subject."""
    body = bodies.get(n.id) if n.id is not None else None
    if body and body.strip():
        return body.replace("\r\n", "\n").strip()
    return n.subject


def notification_state(n: NotificationOverview, bodies: dict[int, str]) -> str | None:
    """Return the sensor state of a notification.

    The description from the body (e.g. "Check fuel outfeeder") is short enough
    for dashboards. Without one, the full text (body, else subject) is used.
    """
    body = bodies.get(n.id) if n.id is not None else None
    return state_text(parse_description(body) or notification_text(n, bodies))


def state_text(text: str | None) -> str | None:
    """Return text usable as entity state: one line, at most 255 characters."""
    if text is None:
        return None
    text = " ".join(text.split())
    if len(text) > STATE_MAX_LENGTH:
        return text[: STATE_MAX_LENGTH - 1] + "…"
    return text


def notification_attributes(
    n: NotificationOverview,
    bodies: dict[int, str],
    solutions: dict[int, list[dict[str, str | None]]] | None = None,
) -> dict[str, Any]:
    """Return the attributes exposed for a notification."""
    return {
        "notification_id": n.id,
        "code": n.error_id,
        "severity": n.type.lower() if n.type else None,
        "timestamp": n.date.isoformat() if n.date else None,
        "unread": n.unread,
        "subject": n.subject,
        "message": notification_text(n, bodies),
        "solutions": (solutions or {}).get(n.id, []) if n.id is not None else [],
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
    bodies: dict[int, str]
    """Body text per notification id, for the notifications whose details are known."""
    solutions: dict[int, list[dict[str, str | None]]]
    """Causes and solutions per notification id (from the same details)."""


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
        # (If the seeding refresh happens during setup, before the event entity
        # exists, notifications created in those few seconds fire no event.)
        self._started_at = dt_util.utcnow()
        self._generation = 0
        self._dropped_ids: set[int] = set()
        # Only the body of a notification's details is kept: the details also
        # contain recipient e-mail addresses and push tokens, which must not leak.
        self._bodies: dict[int, str | None] = {}
        self._solutions: dict[int, list[dict[str, str | None]]] = {}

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

    async def _async_fetch_bodies(self, wanted: list[int]) -> None:
        """Fetch and cache the body of the given notifications (in this order)."""
        missing = [nid for nid in dict.fromkeys(wanted) if nid not in self._bodies]
        if not missing:
            return
        try:
            async with asyncio.timeout(DETAIL_TIMEOUT):
                for nid in missing[:MAX_DETAIL_FETCHES]:
                    # The body is optional: any failure except an auth error
                    # falls back to the subject (and is retried next refresh).
                    try:
                        details = await self.froeling.get_notification(nid)
                        body = details.body if details is not None else None
                    except AuthenticationError:
                        raise
                    except Exception as e:  # noqa: BLE001
                        LOGGER.debug("Fetching notification %s failed: %r", nid, e)
                        continue
                    self._bodies[nid] = body
                    self._solutions[nid] = solution_list(details)
        except AuthenticationError as e:
            raise ConfigEntryAuthFailed from e
        except TimeoutError:
            LOGGER.debug("Timeout fetching notification details")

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

        # New notifications first (newest first, they fire events), then the
        # sensor states per facility (latest notification and latest problem),
        # then the other recent ones, newest first.
        # Bodies are cached, so each notification is fetched only once. Above
        # the per-refresh limit the rest is fetched on the next refreshes; the
        # oldest new notifications then fire with their subject only.
        wanted: list[int] = []
        for notes in new_by_facility.values():
            wanted.extend(n.id for n in reversed(notes) if not is_connection_lost(n))
        recent = {fid: recent_shown(notes) for fid, notes in by_facility.items()}
        for fid, notes in by_facility.items():
            wanted.extend(n.id for n in recent[fid][:1])
            if (problem := latest_problem(notes)) is not None:
                wanted.append(problem.id)
        for shown in recent.values():
            wanted.extend(n.id for n in shown[1:])
        await self._async_fetch_bodies(wanted)
        self._bodies = {
            nid: body for nid, body in self._bodies.items() if nid in current_ids
        }
        self._solutions = {
            nid: sol for nid, sol in self._solutions.items() if nid in current_ids
        }

        self._seen_ids = (self._seen_ids or set()) | current_ids
        self._generation += 1

        return FroelingNotificationData(
            generation=self._generation,
            by_facility=by_facility,
            new_by_facility=new_by_facility,
            bodies={nid: body for nid, body in self._bodies.items() if body},
            solutions={nid: sol for nid, sol in self._solutions.items() if sol},
        )
