"""Servicio de cartelera y venta anticipada simulada de entradas (EP-002)."""
from __future__ import annotations

import hashlib
import threading
from datetime import datetime, timezone

from nightshift.entradas.models import (
    EmailDeliveryStatus,
    EventCatalogResponse,
    EventItem,
    PurchaseResult,
    PurchaseStatus,
    PurchasedTicket,
    TicketEmailDelivery,
    TicketType,
    TicketValidityReport,
    TicketValidityState,
)

_SYNTHETIC_PREFIX = "SYN-USR-"
_DEFAULT_TEST_MAILBOX = "sandbox-tickets@synthetic.velvetnights.local"


def _is_synthetic_identity(identity: str) -> bool:
    """Valida que la identidad pertenece al formato sintetico permitido sin PII."""
    return bool(identity) and identity.startswith(_SYNTHETIC_PREFIX) and "@" not in identity


class EntradasService:
    """Gestiona cartelera sintetica, compras simuladas, envios y validez."""

    def __init__(
        self,
        events: list[EventItem] | None = None,
        test_mailbox: str = _DEFAULT_TEST_MAILBOX,
    ) -> None:
        self._lock = threading.Lock()
        self._events: dict[str, EventItem] = {}
        initial_events = self._default_synthetic_events() if events is None else events
        for event in initial_events:
            self._events[event.event_id] = event
        self._catalog_available = True
        self._test_mailbox = test_mailbox
        self._mail_service_available = True
        self._purchases_by_request: dict[str, object] = {}
        self._tickets_by_locator: dict[str, object] = {}
        self._used_qrs: set[str] = set()
        self._email_deliveries: dict[str, object] = {}

    @staticmethod
    def _default_synthetic_events() -> list[EventItem]:
        return [
            EventItem(
                event_id="EVT-2026-01",
                name="Velvet Opening Night",
                starts_at=datetime(2026, 12, 4, 23, 30, tzinfo=timezone.utc),
                general_price=15.0,
                vip_price=40.0,
                poster_url="/static/posters/velvet-opening.png",
                poster_alt_text="Cartel sintetico de Velvet Opening Night",
            ),
            EventItem(
                event_id="EVT-2026-02",
                name="Neon Pulse Session",
                starts_at=datetime(2026, 12, 11, 23, 59, tzinfo=timezone.utc),
                general_price=18.0,
                vip_price=45.0,
                poster_url="/static/posters/neon-pulse.png",
                poster_alt_text="Cartel sintetico de Neon Pulse Session",
            ),
        ]

    def set_catalog_availability(self, available: bool) -> None:
        """Simula disponibilidad del catalogo de eventos (US-006)."""
        with self._lock:
            self._catalog_available = available

    def set_event_availability(self, event_id: str, available: bool) -> None:
        """Actualiza si un evento esta disponible para reserva (US-006/US-007)."""
        with self._lock:
            event = self._events.get(event_id)
            if event is not None:
                self._events[event_id] = EventItem(
                    event_id=event.event_id,
                    name=event.name,
                    starts_at=event.starts_at,
                    general_price=event.general_price,
                    vip_price=event.vip_price,
                    poster_url=event.poster_url,
                    poster_alt_text=event.poster_alt_text,
                    available=available,
                )

    def list_upcoming_events(
        self, reference_time: datetime | None = None
    ) -> EventCatalogResponse:
        """Devuelve eventos futuros ordenados cronologicamente por fecha mas proxima (US-006)."""
        now = reference_time or datetime.now(timezone.utc)
        with self._lock:
            if not self._catalog_available:
                return EventCatalogResponse(
                    events=(),
                    status="UNAVAILABLE",
                    message="Catalogo temporalmente no disponible. Pulse reintentar.",
                    can_retry=True,
                )
            upcoming = sorted(
                (e for e in self._events.values() if e.starts_at > now),
                key=lambda item: item.starts_at,
            )

        if not upcoming:
            return EventCatalogResponse(
                events=(),
                status="EMPTY",
                message="No hay eventos futuros programados en este momento.",
                can_retry=False,
            )

        return EventCatalogResponse(
            events=tuple(upcoming),
            status="OK",
            message="Cartelera cargada correctamente.",
            can_retry=False,
        )


    def purchase_ticket(
        self,
        request_id: str,
        event_id: str,
        synthetic_identity: str,
        ticket_type: TicketType,
        rrpp_token: str | None = None,
        valid_rrpp_tokens: set[str] | None = None,
        simulate_failure: bool = False,
        purchased_at: datetime | None = None,
    ) -> PurchaseResult:
        """Simula una compra anticipada idempotente usando solo identidades sinteticas (US-007)."""
        now = purchased_at or datetime.now(timezone.utc)
        if not _is_synthetic_identity(synthetic_identity):
            return PurchaseResult(
                status=PurchaseStatus.REJECTED_PII,
                message="Solo se admiten identidades sinteticas de prueba (prefijo SYN-USR-).",
                can_retry=False,
            )

        with self._lock:
            existing = self._purchases_by_request.get(request_id)
            if isinstance(existing, PurchasedTicket):
                return PurchaseResult(
                    status=PurchaseStatus.CONFIRMED,
                    message="Reserva ya confirmada anteriormente (resultado idempotente).",
                    ticket=existing,
                )

            event = self._events.get(event_id)
            if event is None or not event.available:
                return PurchaseResult(
                    status=PurchaseStatus.EVENT_UNAVAILABLE,
                    message="El evento seleccionado ya no esta disponible. Elija otro evento.",
                    can_retry=False,
                )

            if simulate_failure:
                return PurchaseResult(
                    status=PurchaseStatus.FAILED,
                    message="Fallo en la simulacion de reserva. Puede reintentar sin duplicados.",
                    can_retry=True,
                )

            attributed_token = (
                rrpp_token
                if rrpp_token and valid_rrpp_tokens and rrpp_token in valid_rrpp_tokens
                else None
            )
            digest = hashlib.sha256(
                f"{request_id}:{event_id}:{synthetic_identity}".encode("utf-8")
            ).hexdigest()
            locator = f"LOC-{digest[:8].upper()}"
            qr_code = f"QR-TKT-{digest[8:20].upper()}"
            price = event.vip_price if ticket_type == TicketType.VIP else event.general_price

            ticket = PurchasedTicket(
                locator=locator,
                qr_code=qr_code,
                event_id=event_id,
                synthetic_identity=synthetic_identity,
                ticket_type=ticket_type,
                price=price,
                rrpp_token=attributed_token,
                created_at=now,
            )
            self._purchases_by_request[request_id] = ticket
            self._tickets_by_locator[locator] = ticket
            return PurchaseResult(
                status=PurchaseStatus.CONFIRMED,
                message="Reserva simulada confirmada correctamente.",
                ticket=ticket,
            )


    def set_mail_service_availability(self, available: bool) -> None:
        """Simula disponibilidad del servidor de correo de prueba (US-008)."""
        with self._lock:
            self._mail_service_available = available

    def send_ticket_email(
        self,
        locator: str,
        target_mailbox: str | None = None,
    ) -> TicketEmailDelivery:
        """Envia la entrada confirmada unicamente al buzon sintetico configurado (US-008)."""
        recipient = target_mailbox or self._test_mailbox
        with self._lock:
            ticket = self._tickets_by_locator.get(locator)
            if not isinstance(ticket, PurchasedTicket):
                return TicketEmailDelivery(
                    locator=locator,
                    recipient_mailbox=recipient,
                    subject="",
                    body_summary="",
                    qr_payload="",
                    status=EmailDeliveryStatus.TICKET_NOT_FOUND,
                    message="No existe una reserva confirmada para ese localizador.",
                )

            if recipient != self._test_mailbox:
                return TicketEmailDelivery(
                    locator=locator,
                    recipient_mailbox=recipient,
                    subject="",
                    body_summary="",
                    qr_payload="",
                    status=EmailDeliveryStatus.REJECTED_NON_SYNTHETIC,
                    message=(
                        "Envio bloqueado: solo se permite el buzon sintetico "
                        "de prueba configurado."
                    ),
                )

            event = self._events[ticket.event_id]
            subject = f"Tu entrada sintetica para {event.name} ({ticket.locator})"
            body = (
                f"Evento: {event.name} | Fecha: {event.starts_at.isoformat()} | "
                f"Tipo: {ticket.ticket_type.value} | Localizador: {ticket.locator}"
            )

            if not self._mail_service_available:
                return TicketEmailDelivery(
                    locator=locator,
                    recipient_mailbox=self._test_mailbox,
                    subject=subject,
                    body_summary=body,
                    qr_payload=ticket.qr_code,
                    status=EmailDeliveryStatus.PENDING_SERVICE_UNAVAILABLE,
                    message=(
                        "Servicio de correo de prueba no disponible. "
                        "Tu reserva y QR siguen visibles en pantalla."
                    ),
                )

            delivery = TicketEmailDelivery(
                locator=locator,
                recipient_mailbox=self._test_mailbox,
                subject=subject,
                body_summary=body,
                qr_payload=ticket.qr_code,
                status=EmailDeliveryStatus.SENT,
                message="Entrada enviada al buzon sintetico de prueba.",
            )
            self._email_deliveries[locator] = delivery
            return delivery


    def mark_qr_used(self, qr_code: str) -> None:
        """Sincroniza una entrada marcada como validada en puerta por US-001 (US-009)."""
        with self._lock:
            self._used_qrs.add(qr_code)

    def check_ticket_validity(
        self,
        locator: str,
        is_synced: bool = True,
    ) -> TicketValidityReport:
        """Consulta el estado de validez de una entrada por su localizador sintetico (US-009)."""
        if not is_synced:
            return TicketValidityReport(
                locator=locator,
                state=TicketValidityState.UNCONFIRMED,
                icon="sync_problem",
                message="Estado no confirmado por desincronizacion. Vuelva a consultar.",
                can_retry=True,
            )

        with self._lock:
            ticket = self._tickets_by_locator.get(locator)
            if not isinstance(ticket, PurchasedTicket):
                return TicketValidityReport(
                    locator=locator,
                    state=TicketValidityState.UNCONFIRMED,
                    icon="help",
                    message="Localizador no encontrado: no hay un estado confirmado.",
                    can_retry=False,
                )

            if ticket.qr_code in self._used_qrs:
                return TicketValidityReport(
                    locator=locator,
                    state=TicketValidityState.USED,
                    icon="cancel",
                    message="Ya Utilizada: esta entrada ya fue validada en puerta.",
                    can_retry=False,
                )

            return TicketValidityReport(
                locator=locator,
                state=TicketValidityState.VALID,
                icon="check_circle",
                message="Valida: la entrada esta lista para su acceso en puerta.",
                can_retry=False,
            )
