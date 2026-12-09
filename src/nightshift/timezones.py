"""Utilidades compartidas de resolucion de zonas horarias IANA."""
from __future__ import annotations

from datetime import timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_FALLBACK_TIMEZONES: dict[str, tzinfo] = {
    "UTC": timezone.utc,
    "Europe/Madrid": timezone(timedelta(hours=1)),
}


def resolve_timezone(timezone_name: str) -> tzinfo | None:
    """Resuelve la zona horaria IANA con respaldo para entornos Windows sin tzdata."""
    try:
        return ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        return _FALLBACK_TIMEZONES.get(timezone_name)
