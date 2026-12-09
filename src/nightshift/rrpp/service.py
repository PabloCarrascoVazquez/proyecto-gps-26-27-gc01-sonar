"""Servicio de enlaces de invitacion, listas dinamicas y comisiones RRPP (EP-003)."""
from __future__ import annotations

import hashlib
import hmac
import threading
from datetime import datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from nightshift.rrpp.models import (
    BoundaryPolicy,
    CommissionSummary,
    GuestAccessDecision,
    GuestAccessStatus,
    GuestList,
    GuestListRegistration,
    GuestRegistrationStatus,
    InvitationLinkResult,
    RRPPTimeWindow,
    RegistrationResult,
)

_FALLBACK_TIMEZONES: dict[str, tzinfo] = {
    "UTC": timezone.utc,
    "Europe/Madrid": timezone(timedelta(hours=1)),
}


def _resolve_timezone(timezone_name: str) -> tzinfo | None:
    """Resuelve la zona horaria IANA con respaldo para entornos Windows sin tzdata."""
    try:
        return ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        return _FALLBACK_TIMEZONES.get(timezone_name)


_RRPP_HMAC_KEY = b"nightshift-rrpp-synthetic-key-v1"
_BASE_INVITE_URL = "https://velvetnights.synthetic.local/lista"
_SYNTHETIC_PREFIX = "SYN-USR-"


def _sign_token(raw: str) -> str:
    return hmac.new(_RRPP_HMAC_KEY, raw.encode("utf-8"), hashlib.sha256).hexdigest()[:12].upper()


class RRPPService:
    """Gestiona listas de RRPP, inscripciones, validacion en puerta y comisiones."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._lists: dict[str, GuestList] = {}
        self._counter = 0
        self._registrations_by_key: dict[tuple[str, str, str], object] = {}
        self._registrations_by_qr: dict[str, object] = {}
        self._used_list_qrs: set[str] = set()
        self._attributed_qrs: dict[str, str] = {}
        self._validated_qrs_by_rrpp: dict[str, set[str]] = {}

    def create_guest_list(
        self,
        actor_role: str,
        rrpp_synthetic_id: str,
        event_id: str,
        windows: list[RRPPTimeWindow],
        fallback_price: float | None,
        timezone_name: str | None = "Europe/Madrid",
    ) -> InvitationLinkResult:
        """Crea una lista de RRPP con enlace unico firmado sin exponer PII (US-010)."""
        if actor_role.upper() != "RRPP":
            return InvitationLinkResult(
                success=False,
                message="Acceso denegado: solo el rol RRPP puede generar enlaces de invitacion.",
            )
        if not event_id or not windows or fallback_price is None or fallback_price < 0:
            return InvitationLinkResult(
                success=False,
                message="Faltan datos obligatorios: evento, tramos horarios y precio configurado.",
            )
        if any(w.price < 0 or not w.label for w in windows):
            return InvitationLinkResult(
                success=False,
                message="Cada tramo horario debe tener etiqueta y precio valido.",
            )

        with self._lock:
            self._counter += 1
            raw_id = f"{rrpp_synthetic_id}:{event_id}:{self._counter}"
            sig = _sign_token(raw_id)
            token = f"RRPP-{self._counter:04d}-{sig}"
            url = f"{_BASE_INVITE_URL}?ref={token}"
            guest_list = GuestList(
                token=token,
                invitation_url=url,
                rrpp_synthetic_id=rrpp_synthetic_id,
                event_id=event_id,
                windows=tuple(sorted(windows, key=lambda w: w.cutoff_time)),
                fallback_price=fallback_price,
                timezone_name=timezone_name,
                is_open=True,
            )
            self._lists[token] = guest_list

        return InvitationLinkResult(
            success=True,
            message="Lista publicada y enlace unico generado.",
            guest_list=guest_list,
            manual_copy_fallback=url,
        )

    def verify_invitation_token(self, token: str) -> GuestList | None:
        """Verifica si un enlace/token de RRPP existe y no fue alterado (US-010)."""
        with self._lock:
            return self._lists.get(token)


    def close_guest_list(self, token: str) -> bool:
        """Cierra una lista para nuevas inscripciones (US-012)."""
        with self._lock:
            gl = self._lists.get(token)
            if gl is None:
                return False
            self._lists[token] = GuestList(
                token=gl.token,
                invitation_url=gl.invitation_url,
                rrpp_synthetic_id=gl.rrpp_synthetic_id,
                event_id=gl.event_id,
                windows=gl.windows,
                fallback_price=gl.fallback_price,
                timezone_name=gl.timezone_name,
                is_open=False,
            )
            return True

    def register_in_guest_list(
        self,
        token: str,
        synthetic_identity: str,
        event_day: str,
        registered_at: datetime | None = None,
    ) -> RegistrationResult:
        """Registra una identidad sintetica en una lista dinamica de forma idempotente (US-012)."""
        now = registered_at or datetime.now(timezone.utc)
        if not synthetic_identity.startswith(_SYNTHETIC_PREFIX) or "@" in synthetic_identity:
            return RegistrationResult(
                status=GuestRegistrationStatus.REJECTED_PII,
                message="Solo se permiten identidades sinteticas (prefijo SYN-USR-), sin PII.",
            )

        with self._lock:
            gl = self._lists.get(token)
            if gl is None:
                return RegistrationResult(
                    status=GuestRegistrationStatus.INVALID_LINK,
                    message="Enlace de RRPP desconocido o alterado.",
                )
            if not gl.timezone_name:
                return RegistrationResult(
                    status=GuestRegistrationStatus.TIMEZONE_MISSING,
                    message="La lista no tiene zona horaria configurada y no admite altas.",
                )
            if not gl.is_open:
                return RegistrationResult(
                    status=GuestRegistrationStatus.LIST_CLOSED,
                    message="La lista esta cerrada y no acepta nuevas inscripciones.",
                )

            dedup_key = (token, synthetic_identity, event_day)
            existing = self._registrations_by_key.get(dedup_key)
            if isinstance(existing, GuestListRegistration):
                return RegistrationResult(
                    status=GuestRegistrationStatus.EXISTING,
                    message="Inscripcion ya existente para esta lista y fecha.",
                    registration=existing,
                )

            qr_sig = _sign_token(f"{token}:{synthetic_identity}:{event_day}")
            qr_code = f"QR-LST-{qr_sig}"
            reg = GuestListRegistration(
                qr_code=qr_code,
                list_token=token,
                rrpp_synthetic_id=gl.rrpp_synthetic_id,
                event_id=gl.event_id,
                event_day=event_day,
                synthetic_identity=synthetic_identity,
                registered_at=now,
            )
            self._registrations_by_key[dedup_key] = reg
            self._registrations_by_qr[qr_code] = reg
            self._attributed_qrs[qr_code] = gl.rrpp_synthetic_id
            return RegistrationResult(
                status=GuestRegistrationStatus.REGISTERED,
                message="Inscripcion confirmada con condiciones dinamicas.",
                registration=reg,
            )


    def validate_guest_list_qr(
        self,
        qr_code: str,
        server_time: datetime | None,
        boundary_policy: BoundaryPolicy | None = None,
    ) -> GuestAccessDecision:
        """Valida un QR de lista en puerta usando hora del servidor y zona horaria (US-013)."""
        if server_time is None:
            return GuestAccessDecision(
                qr_code=qr_code,
                status=GuestAccessStatus.UNCONFIRMED_CONFIG,
                icon="sync_problem",
                message="Servicio de hora del servidor no disponible.",
                applied_price=None,
                admitted=False,
            )

        with self._lock:
            reg = self._registrations_by_qr.get(qr_code)
            if not isinstance(reg, GuestListRegistration):
                return GuestAccessDecision(
                    qr_code=qr_code,
                    status=GuestAccessStatus.INVALID_QR,
                    icon="error",
                    message="Referencia de lista desconocida o alterada.",
                    applied_price=None,
                    admitted=False,
                )

            if qr_code in self._used_list_qrs:
                return GuestAccessDecision(
                    qr_code=qr_code,
                    status=GuestAccessStatus.ALREADY_USED,
                    icon="warning",
                    message="Referencia ya utilizada.",
                    applied_price=None,
                    admitted=False,
                )

            gl = self._lists[reg.list_token]
            if not gl.timezone_name:
                return GuestAccessDecision(
                    qr_code=qr_code,
                    status=GuestAccessStatus.UNCONFIRMED_CONFIG,
                    icon="help",
                    message="Zona horaria no configurada para el evento.",
                    applied_price=None,
                    admitted=False,
                )

            tz = _resolve_timezone(gl.timezone_name)
            if tz is None:
                return GuestAccessDecision(
                    qr_code=qr_code,
                    status=GuestAccessStatus.UNCONFIRMED_CONFIG,
                    icon="help",
                    message="Zona horaria invalida para el evento.",
                    applied_price=None,
                    admitted=False,
                )
            local_time = server_time.astimezone(tz).time().replace(tzinfo=None)

            matched_window: RRPPTimeWindow | None = None
            for window in gl.windows:
                if local_time == window.cutoff_time:
                    if boundary_policy is None:
                        return GuestAccessDecision(
                            qr_code=qr_code,
                            status=GuestAccessStatus.UNCONFIRMED_CONFIG,
                            icon="help",
                            message="Instante limite exacto sin regla inclusiva/exclusiva aprobada.",
                            applied_price=None,
                            admitted=False,
                        )
                    if boundary_policy == BoundaryPolicy.INCLUSIVE:
                        matched_window = window
                        break
                    continue
                if local_time < window.cutoff_time:
                    matched_window = window
                    break

            self._used_list_qrs.add(qr_code)
            self._validated_qrs_by_rrpp.setdefault(reg.rrpp_synthetic_id, set()).add(qr_code)

            if matched_window is not None:
                return GuestAccessDecision(
                    qr_code=qr_code,
                    status=GuestAccessStatus.VALID_IN_WINDOW,
                    icon="check_circle",
                    message=f"Acceso valido ({matched_window.label}): {matched_window.condition_description}.",
                    applied_price=matched_window.price,
                    admitted=True,
                )

            return GuestAccessDecision(
                qr_code=qr_code,
                status=GuestAccessStatus.OUT_OF_TIME,
                icon="schedule",
                message=f"Fuera de hora: tarifa configurada {gl.fallback_price:.2f} EUR.",
                applied_price=gl.fallback_price,
                admitted=True,
            )


    def register_attributed_purchase(self, rrpp_synthetic_id: str, qr_code: str) -> None:
        """Asocia una entrada comprada (US-007) a un RRPP para trazabilidad (US-011)."""
        with self._lock:
            self._attributed_qrs[qr_code] = rrpp_synthetic_id

    def record_door_validation(self, qr_code: str) -> bool:
        """Registra reactivamente una validacion de puerta (US-001) sin duplicar asistentes (US-011)."""
        with self._lock:
            rrpp_id = self._attributed_qrs.get(qr_code)
            if rrpp_id is None:
                return False
            self._validated_qrs_by_rrpp.setdefault(rrpp_id, set()).add(qr_code)
            return True

    def get_commission_summary(
        self,
        rrpp_synthetic_id: str,
        approved_rate: float | None = None,
    ) -> CommissionSummary:
        """Calcula asistentes unicos validados y comision simulada del RRPP (US-011)."""
        with self._lock:
            attributed_count = sum(
                1 for owner in self._attributed_qrs.values() if owner == rrpp_synthetic_id
            )
            validated_count = len(self._validated_qrs_by_rrpp.get(rrpp_synthetic_id, set()))

        if approved_rate is None:
            return CommissionSummary(
                rrpp_synthetic_id=rrpp_synthetic_id,
                attributed_registrations=attributed_count,
                validated_unique_attendees=validated_count,
                approved_rate=None,
                simulated_commission=None,
                commission_status="Pendiente de tarifa aprobada",
            )

        return CommissionSummary(
            rrpp_synthetic_id=rrpp_synthetic_id,
            attributed_registrations=attributed_count,
            validated_unique_attendees=validated_count,
            approved_rate=approved_rate,
            simulated_commission=round(validated_count * approved_rate, 2),
            commission_status="Calculada con tarifa configurada",
        )
