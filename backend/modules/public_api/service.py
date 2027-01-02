"""
Servicio del portal publico: dueno de la transaccion de la reserva (B1-12).

Hasta el 2026-09-19 todo esto vivia en ``create_public_booking`` (371 lineas
en el router, con sus commits). Se movio aca con el patron de
``appointments``: el router hace HTTP (rate limit, bypass de tenant,
idempotencia) y el service orquesta la transaccion. El orden de las guardas
es el mismo de antes y lo fijan los tests de caracterizacion
(``tests/integration/test_caracterizacion_alta_publica.py``):

- rechazos (tienda suspendida, antelacion, OTP, campos, promo) antes de
  escribir nada;
- el lock del profesional se toma dentro del savepoint del alta, antes de
  leer disponibilidad (``PublicRepository.create_appointment``, regla 4);
- commit del alta -> invalidacion del cache -> link de Mercado Pago fuera de
  la transaccion -> compensacion si falla (regla 5, B1-10).

La autogestion del cliente (cancelar y reprogramar, antes 111 y 200 lineas
en el router) vive tambien aca; la fijan los tests de
``tests/integration/test_caracterizacion_autogestion.py``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import structlog
from fastapi import status
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import and_, delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import noload

from core.availability_cache import invalidate_availability
from core.circuit_breaker import CircuitBreakerOpenError
from core.config import settings
from core.database import _apply_tenant_context
from core.exceptions import (
    AppException,
    AppointmentConflictException,
    AppointmentNotFoundException,
    BookingNoticeException,
    OTPException,
    PermissionDeniedException,
    ServiceNotFoundException,
    StaffNotFoundException,
    StoreNotFoundException,
    ValidationException,
)
from core.feature_flags import is_store_feature_enabled
from core.idempotency import OperationReference
from core.rate_limit import (
    rate_limit_ip_key,
    subject_quota_allows,
    subject_quota_exhausted,
)
from core.utils import (
    BOOKING_HORIZON_DAYS,
    ensure_utc_aware,
    local_day_start,
    today_local,
    within_booking_horizon,
)
from modules.appointments.guards import (
    awaits_payment,
    is_active,
    reject_already_cancelled,
    reject_inactive,
)
from infrastructure.persistence.models.appointment import BOOKED_VIA_PORTAL
from modules.appointments.model import Appointment, AppointmentStatus
from modules.appointments.replay import require_same_operation
from modules.billing.dependencies import reject_new_public_business_when_suspended
from modules.notifications.model import NotificationType
from modules.notifications.tasks import (
    enqueue_confirmation_email,
    enqueue_registration_email,
    is_deliverable_email,
)
from modules.legal.versions import AcceptedVersions, check_accepted_versions
from modules.otp.service import OtpService, mask_phone
from modules.payments.deposit_channels import (
    channel_for,
    DepositChannel,
    DepositChannels,
    FAR_WHATSAPP_RESCHEDULE_DENIED,
    DepositChannelUnavailableError,
    FarBookingRequiresMercadoPagoError,
    FarBookingUnavailableError,
    deposit_channels_for,
    deposit_channels_from,
    far_booking_blocked,
    is_far_booking,
    is_far_day,
    provider_for,
    report_deposit_channel_unavailable,
    report_far_booking_unavailable,
    resolve_deposit_channel,
    whatsapp_hold_deadline,
)
from modules.payments.deposit_rules import (
    UNKNOWN_HISTORY,
    ClientHistory,
    DepositDecision,
    DepositRules,
    SelectionDeposit,
    decide_deposit,
    decide_selection_deposit,
    selection_deposit_mode,
)
from modules.payments.model import (
    PAYMENT_PROVIDER_MANUAL,
    PAYMENT_PROVIDER_MERCADOPAGO,
    JsonValue,
    OutboxMessage,
    Payment,
    PaymentGatewayConfig,
)
from modules.payments.repository import PaymentRepository
from modules.payments.service import (
    MercadoPagoAPIError,
    PaymentGatewayNotConnectedError,
    ProviderPreferenceWithoutLinkError,
    carry_manual_deposit,
    ensure_payment_preference,
    expire_live_charge,
    expire_unsealed_preference,
    mercadopago_budget,
)
from modules.promotions.model import PromotionRedemption
from modules.promotions.service import PromotionQuote, quote_promotion, redeem_promotion
from modules.public_api.repository import (
    ExtraServicesForBooking,
    PublicRepository,
    RangeRejection,
    StaffCannotPerformSelection,
    technical_client_email,
)
from modules.public_api.schemas import (
    ClientCancelRequest,
    ClientRescheduleRequest,
    PublicAddonChoice,
    PublicBookingAddonLine,
    PUBLIC_BOOKING_EMAIL_REQUIRED,
    PublicBookingCreate,
    PublicBookingExtraService,
    PublicBookingResponse,
)
from modules.services.addons import (
    NO_ADDONS,
    AddonChoice,
    AddonSelectionError,
    AddonsQuote,
    lines_from_snapshot,
    price_selection,
    price_selection_for_services,
    snapshot_label,
)
from modules.services.selection import (
    NO_EXTRA_SERVICES,
    ExtraServices,
    extra_lines_from_snapshot,
    has_duplicates,
    price_extra_services,
    rescheduled_duration,
    services_label,
    snapshot_items,
    snapshot_price,
    too_long,
)
from modules.services.selection_errors import (
    require_selection_allowed,
    services_too_long,
)
from modules.services.model import Service
from modules.services.repository import ServiceRepository
from modules.staff.model import Staff
from modules.stores.model import Store
from modules.users.model import User
from modules.waitlist.events import publish_slot_released
from modules.waitlist.offers import mark_booked

logger = structlog.get_logger()


# ---------------------------------------------------------------------------
# Reglas puras (antes en el router)
# ---------------------------------------------------------------------------


def payment_hold_deadline(starts_at: datetime) -> datetime:
    """Hasta cuando se retiene el slot de un turno que espera el pago de la seña.

    Nunca mas alla del horario del turno. Devuelve el valor con la misma
    conciencia de zona horaria que ``starts_at`` para no mezclar naive y aware.
    """
    is_naive = starts_at.tzinfo is None
    reference = starts_at.replace(tzinfo=timezone.utc) if is_naive else starts_at
    deadline = min(
        datetime.now(timezone.utc) + timedelta(minutes=settings.PAYMENT_HOLD_MINUTES),
        reference,
    )
    return deadline.replace(tzinfo=None) if is_naive else deadline


def deposit_hold_deadline(channel: DepositChannel, starts_at: datetime) -> datetime:
    """Hasta cuando se retiene el turno segun por donde se paga la sena.

    Mercado Pago: la ventana corta de siempre (``payment_hold_deadline``).
    WhatsApp: hasta dos horas antes del turno, con un piso
    (``deposit_channels.whatsapp_hold_deadline``, decision de Mateo
    2026-10-03).
    """
    if channel == "whatsapp":
        return whatsapp_hold_deadline(starts_at)
    return payment_hold_deadline(starts_at)


def _normalize_custom_field_value(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()


def validate_custom_fields(
    store: Store, custom_fields: dict[str, str] | None
) -> dict[str, str]:
    configured_fields = store.custom_client_fields or []
    configured_by_key = {
        field.get("key"): field
        for field in configured_fields
        if isinstance(field, dict) and field.get("key")
    }
    incoming = custom_fields or {}

    unknown_keys = [key for key in incoming if key not in configured_by_key]
    if unknown_keys:
        raise ValidationException(
            message=f"Campos extra invalidos: {', '.join(sorted(unknown_keys))}"
        )

    normalized: dict[str, str] = {}
    for key, raw_value in incoming.items():
        value = _normalize_custom_field_value(raw_value)
        if len(value) > 500:
            raise ValidationException(
                message=f"El campo extra '{key}' supera el maximo permitido"
            )

        field_config = configured_by_key[key]
        if field_config.get("type") == "select" and value:
            allowed_values = {
                str(option.get("value", "")).strip()
                for option in (field_config.get("options") or [])
                if isinstance(option, dict)
            }
            if allowed_values and value not in allowed_values:
                raise ValidationException(
                    message=f"Valor invalido para el campo '{field_config.get('label') or key}'"
                )
        normalized[key] = value

    missing_required = [
        str(field.get("label") or field.get("key") or "")
        for field in configured_fields
        if field.get("required")
        and not normalized.get(field.get("key", ""), "").strip()
    ]
    if missing_required:
        raise ValidationException(
            message=f"Faltan campos requeridos: {', '.join(missing_required)}"
        )

    return {key: value for key, value in normalized.items() if value}


# Horizonte de la disponibilidad publica (F1-11, decision 14 del dueno).
PUBLIC_AVAILABILITY_PAST_DAYS = 1
PUBLIC_AVAILABILITY_FUTURE_DAYS = BOOKING_HORIZON_DAYS


def require_public_availability_day(day: date) -> date:
    """El dia de una consulta ANONIMA de disponibilidad, o 422.

    Entre ayer y hoy + 120 dias locales (F1-11): cada fecha es una clave de
    cache y la fecha libre dejaba su cardinalidad sin tope. La aplican
    ``/public/availability`` y la rama sin token de
    ``/appointments/availability`` (revision de perf/f4-back), que comparten
    claves.
    """
    today = today_local()
    earliest = today - timedelta(days=PUBLIC_AVAILABILITY_PAST_DAYS)
    latest = today + timedelta(days=PUBLIC_AVAILABILITY_FUTURE_DAYS)
    if not earliest <= day <= latest:
        raise ValidationException(
            "La fecha esta fuera del rango de reservas: elegi una entre ayer "
            f"y los proximos {PUBLIC_AVAILABILITY_FUTURE_DAYS} dias"
        )
    return day


# Turnos futuros activos por telefono y tienda que el portal deja tomar
# (paquete antiabuso, S2; mismo criterio que ``MAX_OPEN_ENTRIES_PER_PHONE`` de
# la lista de espera). Cuentan todos los del cliente, los cargue quien los
# cargue; el panel no se limita.
MAX_FUTURE_BOOKINGS_PER_PHONE = 3


def too_many_future_bookings() -> AppException:
    """409 de la reserva publica de un telefono que ya tiene el tope."""
    return AppException(
        message=(
            f"Ya tenés {MAX_FUTURE_BOOKINGS_PER_PHONE} turnos reservados en esta "
            "tienda. Si necesitás otro, escribile a la tienda."
        ),
        http_status=status.HTTP_409_CONFLICT,
        error_code="TOO_MANY_FUTURE_BOOKINGS",
    )


# Reservas publicas EXITOSAS por IP y tienda en el dia (paquete antiabuso,
# S3). Cubetas fijas de 24 h alineadas a UTC (las del limitador). La IP no se
# guarda: el limitador la hashea en la clave.
PUBLIC_BOOKING_DAILY_ACTION = "public:booking:daily-per-ip-store"
PUBLIC_BOOKINGS_PER_IP_PER_STORE_PER_DAY = 10
PUBLIC_BOOKING_DAILY_WINDOW_SECONDS = 24 * 60 * 60


def _daily_quota_subject(store_id: str, client_ip: str) -> str:
    # IPv6 por su /64, como todo limite por IP (#277).
    return f"{store_id}:{rate_limit_ip_key(client_ip)}"


async def require_daily_booking_quota(store_id: str, client_ip: str) -> None:
    """429 si esta IP ya hizo las reservas del dia en esta tienda.

    Solo LEE (``subject_quota_exhausted``): el cupo se gasta despues de una
    reserva hecha (``consume_daily_booking_quota``), asi un 409 o un 422 no
    lo consumen. Redis caido: ``public-write`` falla cerrada (503) antes de
    escribir.
    """
    retry_after = await subject_quota_exhausted(
        PUBLIC_BOOKING_DAILY_ACTION,
        _daily_quota_subject(store_id, client_ip),
        limit=PUBLIC_BOOKINGS_PER_IP_PER_STORE_PER_DAY,
        window_seconds=PUBLIC_BOOKING_DAILY_WINDOW_SECONDS,
    )
    if retry_after is None:
        return
    raise AppException(
        message=(
            "Alcanzaste el límite de reservas por hoy. Si necesitás otra, "
            "escribile a la tienda."
        ),
        http_status=status.HTTP_429_TOO_MANY_REQUESTS,
        error_code="BOOKING_DAILY_LIMIT",
        headers={"Retry-After": str(retry_after)},
    )


async def consume_daily_booking_quota(store_id: str, client_ip: str) -> None:
    """Gasta una unidad del cupo diario. Nunca levanta: la reserva ya esta
    hecha, y un Redis caido aca (503 de la politica) la haria parecer
    fallida. El limitador ya dejo el warning con la accion."""
    try:
        await subject_quota_allows(
            PUBLIC_BOOKING_DAILY_ACTION,
            _daily_quota_subject(store_id, client_ip),
            limit=PUBLIC_BOOKINGS_PER_IP_PER_STORE_PER_DAY,
            window_seconds=PUBLIC_BOOKING_DAILY_WINDOW_SECONDS,
        )
    except AppException:
        logger.warning("public_booking_daily_quota_not_consumed", store_id=store_id)


# Menos que esto entre que se abre el formulario y se manda no lo llena una
# persona (S4): lo manda un script.
MIN_FORM_ELAPSED_MS = 2500


def reject_bot_submission(data: PublicBookingCreate) -> None:
    """400 neutro si la reserva cayo en la trampa para bots (S4).

    El campo oculto ``website`` con algo adentro, o un formulario mandado en
    menos de ``MIN_FORM_ELAPSED_MS``. Corre antes de cualquier lectura o
    escritura y antes de la cuota diaria: un bot no gasta el cupo de la IP ni
    deja ficha. Sin los campos pasa (clientes viejos). El mensaje no dice por
    que: un bot no aprende que corregir.
    """
    rapido = (
        data.form_elapsed_ms is not None and data.form_elapsed_ms < MIN_FORM_ELAPSED_MS
    )
    if not data.website and not rapido:
        return
    logger.warning(
        "public_booking_rejected_as_bot",
        service_id=data.service_id,
        reason="honeypot" if data.website else "too_fast",
    )
    raise AppException(
        message="No pudimos registrar la reserva. Probá de nuevo.",
        http_status=status.HTTP_400_BAD_REQUEST,
        error_code="BOOKING_REJECTED",
    )


def booking_horizon_exceeded() -> AppException:
    """422 de una reserva o reprogramacion del portal mas alla de los 120
    dias (paquete antiabuso, D-20261022-01, propuesta por Mateo, pendiente
    de OK del dueno). Antes la unica cota era la de 2 anios contra el
    desborde: un POST directo tomaba cupos de todo el anio que la grilla no
    ofrece. El panel y la lista de espera de la tienda no pasan por aca."""
    return AppException(
        message=f"Podés reservar hasta {BOOKING_HORIZON_DAYS} días adelante.",
        http_status=status.HTTP_422_UNPROCESSABLE_CONTENT,
        error_code="BOOKING_HORIZON_EXCEEDED",
    )


async def far_day_closed_by_deposit(
    db: AsyncSession,
    *,
    store_id: str,
    service_public_ids: Sequence[str],
    day: date,
) -> bool:
    """El dia lejano no se ofrece en la grilla publica: la seleccion pide
    sena obligatoria y la tienda no tiene Mercado Pago usable, asi que el alta
    lo rechazaria con 422 ``FAR_BOOKING_UNAVAILABLE`` (decision de Mateo,
    2026-10-20; ``deposit_channels.far_booking_blocked``).

    Para un dia de los proximos 30 no toca la base. Para uno lejano, UNA
    sentencia: los servicios elegidos con su tienda (sin la cascada de sus
    horarios comerciales) y la config de MP de la tienda en un LEFT JOIN
    (revision de la PR #236: eran hasta cuatro).
    """
    if not is_far_day(day):
        return False
    filas = (
        await db.execute(
            select(Service, Store, PaymentGatewayConfig)
            .join(Store, Store.id == Service.store_id)
            .outerjoin(
                PaymentGatewayConfig,
                and_(
                    PaymentGatewayConfig.store_id == Store.id,
                    PaymentGatewayConfig.provider == PAYMENT_PROVIDER_MERCADOPAGO,
                ),
            )
            .where(
                Service.store_id == store_id,
                Service.public_id.in_(sorted(set(service_public_ids))),
                Service.is_active.is_(True),
            )
            .options(noload(Store.schedules))
        )
    ).all()
    if not filas:
        return False
    store, gateway = filas[0][1], filas[0][2]
    return far_booking_blocked(
        [fila[0] for fila in filas],
        store,
        deposit_channels_from(store, gateway),
        starts_at=local_day_start(day),
    )


# ---------------------------------------------------------------------------
# Autogestion: que puede hacer el cliente con SU turno (una sola fuente)
# ---------------------------------------------------------------------------

_CLIENT_PAYMENT_IN_PROGRESS = (
    "Este turno tiene un pago en curso. Para cancelarlo o cambiarlo, "
    "comunicate con la tienda."
)
_CLIENT_PAID_RESCHEDULE = (
    "Este turno ya tiene un pago registrado; contactá a la tienda para reprogramarlo."
)


def client_cancel_denial(
    appointment: Appointment,
    *,
    cancellation_hours: int,
    live_charge_provider: str | None,
    now: datetime | None = None,
) -> AppException | None:
    """Por que el cliente NO puede cancelar este turno; ``None`` si puede.

    Unica fuente de la regla: la usan ``cancel_by_client`` (levanta lo que
    devuelve) y el flag ``can_cancel`` del historial, que antes repetia parte
    de las condiciones a mano y mostraba "Cancelar" en turnos que rebotaban.
    El orden es el de la accion: cobro vivo (``awaits_payment``, la condicion
    de la guarda del panel, con un mensaje para el cliente) y despues la
    ventana de la tienda.

    ``live_charge_provider``: el ``Payment.provider`` del cobro vivo del turno
    (un link de MP, o un link del panel sobre un turno confirmado, D1
    2026-09-25), o None si no tiene. Lo calcula el llamador con
    ``live_charge_provider_of``: la accion con
    ``PaymentRepository.live_charge_provider``, el historial en su mismo
    SELECT.

    Una sena por WhatsApp pendiente (proveedor ``manual``) NO frena al cliente
    (propuesta del coordinador aceptada por Mateo, 2026-10-03): la regla del
    cobro vivo existe por la carrera con Mercado Pago (pagar un link de un
    turno que se suelta), y por WhatsApp no pasa plata por la plataforma.
    Cancelar vence ese cobro por el grafo (``cancel_by_client``).
    """
    sena_por_whatsapp = live_charge_provider == PAYMENT_PROVIDER_MANUAL
    if (
        awaits_payment(appointment, live_payment=live_charge_provider is not None)
        and not sena_por_whatsapp
    ):
        return AppException(
            message=_CLIENT_PAYMENT_IN_PROGRESS,
            http_status=status.HTTP_409_CONFLICT,
            error_code="PAYMENT_APPOINTMENT_REQUIRES_RELEASE",
        )
    ahora = now or now_compatible_with(appointment.starts_at)
    hours_until = (appointment.starts_at - ahora).total_seconds() / 3600
    if hours_until < cancellation_hours:
        return AppException(
            message=f"Solo se puede cancelar con {cancellation_hours}h de anticipación",
            http_status=status.HTTP_409_CONFLICT,
            error_code="CANCELLATION_WINDOW_EXPIRED",
        )
    return None


def client_reschedule_denial(
    appointment: Appointment,
    *,
    cancellation_hours: int,
    paid: bool,
    live_charge_provider: str | None,
    now: datetime | None = None,
) -> AppException | None:
    """Por que el cliente NO puede reprogramar este turno; ``None`` si puede.

    Reprogramar cancela el original: primero las reglas de cancelar
    (AUD2-B1-02). Despues, un pago acreditado: el ``Payment`` quedaria
    huerfano apuntando al turno cancelado y el nuevo apareceria impago; eso lo
    maneja la tienda. ``paid`` sale de
    ``PublicRepository.paid_appointment_ids`` (cobro acreditado o resto vivo,
    D-20261008-01). Una sena por WhatsApp
    pendiente se reprograma con el turno (``reschedule_by_client``).
    """
    denial = client_cancel_denial(
        appointment,
        cancellation_hours=cancellation_hours,
        live_charge_provider=live_charge_provider,
        now=now,
    )
    if denial is not None:
        return denial
    if paid:
        return AppException(
            message=_CLIENT_PAID_RESCHEDULE,
            http_status=status.HTTP_409_CONFLICT,
            error_code="PAID_APPOINTMENT_RESCHEDULE_DENIED",
        )
    return None


def client_may_leave(appointment: Appointment) -> bool:
    """El grafo de estados deja pasar el turno a ``cancelled`` (cancelar y
    reprogramar lo hacen). Es el mismo grafo que aplica
    ``apply_status_transition``: un terminal no se ofrece. Misma regla que
    la guarda de las acciones (``appointments.guards.is_active``)."""
    return is_active(appointment)


async def require_recent_client_otp(
    db: AsyncSession, *, store_id: str, phone: str, client_token: str | None
) -> None:
    """Autogestion: el email verificado tiene que ser el de ESA ficha, y quien
    pregunta tiene que traer el token de esa verificacion.

    Un OTP prueba posesion del EMAIL, no del telefono, y `/public/otp/request`
    es publico: quien pedia el codigo elegia el buzon. Con el predicado viejo
    (`is_recently_verified(store_id, phone)`) saber un telefono ajeno y poner el
    email propio alcanzaba para listar, cancelar y reprogramar los turnos de esa
    persona. 2026-09-20.

    2026-10-14: la verificacion tampoco estaba atada a QUIEN pregunta. Durante
    sus 30 minutos, cualquiera con el telefono y el ``store_public_id`` entraba
    desde otro dispositivo. Ahora se exige ademas el token que
    ``/public/otp/verify`` le devolvio a quien verifico (``X-Client-Token``,
    ``modules/otp/client_token.py``).
    """
    service = OtpService(db)
    if not await service.is_self_service_allowed(
        store_id=store_id, phone=phone, client_token=client_token
    ):
        # El motivo se resuelve SOLO en el camino de rechazo y va al log del
        # servidor: es lo unico con lo que se atiende el ticket de un cliente
        # legitimo trabado, y antes los 403 de OTP salian sin ninguna traza
        # (`main.py` no loguea `AppException`). Nunca el token.
        logger.warning(
            "otp_self_service_denied",
            store_id=store_id,
            phone=mask_phone(phone),
            reason=await service.self_service_reason(
                store_id=store_id, phone=phone, client_token=client_token
            ),
        )
        # Mensaje NEUTRO (regla 20): no dice si el telefono no es cliente, si
        # la ficha no tiene email cargado o si el codigo se verifico contra
        # otro. Cualquiera de las tres seria un oraculo anonimo.
        raise OTPException(
            message="Se requiere validar OTP antes de autogestionar turnos",
            error_code="OTP_VERIFICATION_REQUIRED",
            http_status=status.HTTP_403_FORBIDDEN,
        )


def now_compatible_with(value: datetime) -> datetime:
    now = datetime.now(timezone.utc)
    return now if value.tzinfo else now.replace(tzinfo=None)


def decide(
    service: Service,
    store: Store,
    *,
    price: Decimal,
    starts_at: datetime,
    history: ClientHistory,
    now: datetime | None = None,
) -> DepositDecision:
    now = now or datetime.now(timezone.utc)
    return decide_deposit(
        service,
        price=price,
        notice=starts_at - now,
        rules=DepositRules.from_store(store),
        history=history,
    )


def decide_selection(
    services: Sequence[Service],
    store: Store,
    *,
    price: Decimal,
    starts_at: datetime,
    history: ClientHistory,
    now: datetime | None = None,
) -> SelectionDeposit:
    """La sena de un turno de uno o varios servicios: la regla mas alta sobre
    el TOTAL (``deposit_rules.decide_selection_deposit``, decision de Mateo
    2026-10-16). Con un servicio es ``decide``."""
    now = now or datetime.now(timezone.utc)
    return decide_selection_deposit(
        services,
        price=price,
        notice=starts_at - now,
        rules=DepositRules.from_store(store),
        history=history,
    )


async def resolve_extra_services(
    repo: PublicRepository,
    store: Store,
    principal: Service,
    extra_public_ids: Sequence[str],
) -> tuple[Service, ...]:
    """Los servicios extra elegidos, validados ANTES de escribir nada.

    Flag de la tienda y tope de cantidad (``require_selection_allowed``), 404
    neutro (el de un servicio invalido) si uno se repite, es el principal, es
    de otra tienda, esta inactivo o no existe, y 422 ``SERVICES_TOO_LONG`` si la
    suma de duraciones pasa el tope. Sin extras no consulta la base.
    """
    require_selection_allowed(store.feature_flags, extra_public_ids)
    if not extra_public_ids:
        return ()
    if has_duplicates(principal.public_id, extra_public_ids):
        raise ServiceNotFoundException(identifier=principal.public_id)
    extras = await repo.get_services_by_public_ids(store.id, extra_public_ids)
    if len(extras) != len(extra_public_ids):
        encontrados = {extra.public_id for extra in extras}
        faltante = next(pid for pid in extra_public_ids if pid not in encontrados)
        raise ServiceNotFoundException(identifier=faltante)
    minutos = principal.duration_minutes + sum(e.duration_minutes for e in extras)
    if too_long(minutos):
        raise services_too_long()
    return tuple(extras)


def gross_total(
    base_price: Decimal, extras: ExtraServices, addons: AddonsQuote
) -> Decimal:
    """Servicio principal + servicios extra + adicionales, antes de la promo.
    Sin extras, la suma de siempre (servicio + adicionales)."""
    total = base_price + addons.total
    return total + extras.amount if extras.lines else total


def addon_unavailable() -> AppException:
    """422 neutro: el adicional no existe, es de otro servicio, se repitio o
    pide mas que el maximo. El front vuelve a pedir el catalogo."""
    return AppException(
        message="Alguno de los adicionales elegidos ya no está disponible",
        http_status=status.HTTP_422_UNPROCESSABLE_ENTITY,
        error_code="ADDON_UNAVAILABLE",
    )


async def quote_addons(
    db: AsyncSession,
    service: Service,
    choices: Sequence[AddonChoice],
    extra_services: Sequence[Service] = (),
) -> AddonsQuote:
    """Cotiza los adicionales elegidos contra el catalogo VIGENTE del servicio.

    La misma funcion pura (``services.addons.price_selection``) para el
    preview y el alta: lo que se muestra es lo que se cobra. Sin elegidos no
    consulta la base. Con ``extra_services`` (2026-10-16) cada adicional
    tiene que ser de alguno de los servicios elegidos y su linea dice de cual
    (``price_selection_for_services``), con la misma consulta.
    """
    if not choices:
        return NO_ADDONS
    ids = [service.id, *(extra.id for extra in extra_services)]
    catalog = await ServiceRepository(db).addons_for(str(service.store_id), ids)
    try:
        if not extra_services:
            return price_selection(
                catalog.get(service.id, []),
                choices,
                service_id=service.id,
            )
        return price_selection_for_services(
            [addon for sid in ids for addon in catalog.get(sid, [])],
            choices,
            service_ids=ids,
        )
    except AddonSelectionError:
        raise addon_unavailable() from None


def _addon_choices(addons: list[PublicAddonChoice]) -> list[AddonChoice]:
    return [AddonChoice(addon.addon_id, addon.quantity) for addon in addons]


def service_label(
    service_name: str, snapshot: object, extra_services_snapshot: object = None
) -> str:
    """``Unas (+ Strass x6)`` para el aviso al dueno; el nombre solo sin
    adicionales. Con servicios extra, ``Corte + Barba (+ Strass x6)``."""
    nombre = services_label(service_name, extra_services_snapshot)
    extras = snapshot_label(snapshot)
    return f"{nombre} (+ {extras})" if extras else nombre


def extra_service_items(snapshot: object) -> list[PublicBookingExtraService]:
    """Los servicios extra congelados del turno para la respuesta."""
    return [
        PublicBookingExtraService(
            public_id=public_id,
            name=name,
            duration_minutes=minutes,
            price=float(snapshot_price(line)),
        )
        for (public_id, name, minutes), line in zip(
            snapshot_items(snapshot), extra_lines_from_snapshot(snapshot)
        )
    ]


def addon_lines(snapshot: object) -> list[PublicBookingAddonLine]:
    """Las lineas congeladas del turno para la respuesta."""
    return [
        PublicBookingAddonLine(
            addon_id=str(line.get("addon_id", "")),
            name=str(line.get("name", "")),
            unit_price=float(Decimal(str(line.get("unit_price", "0")))),
            quantity=int(line.get("quantity", 0)),
            amount=float(Decimal(str(line.get("amount", "0")))),
        )
        for line in lines_from_snapshot(snapshot)
    ]


async def revert_failed_booking(
    db: AsyncSession, redis: Redis, appointment: Appointment
) -> None:
    """Compensa un booking cuyo link de pago fallo DESPUES del commit.

    Como el link de Mercado Pago se genera fuera de la transaccion que sostiene
    el lock (fix del DoS), el turno + Payment ya estan persistidos cuando MP
    falla. Se revierten para no dejar el slot retenido ni un pago sin link, y
    para que un reintento pueda crear el turno limpio. Reemplaza al rollback del
    savepoint que existia cuando el HTTP corria dentro de la transaccion.

    La agenda vuelve atras, asi que se invalida la disponibilidad (B1-10):
    sin eso, quien la hubiera leido entre el commit y la compensacion dejaba
    el slot cacheado como ocupado hasta que vencia el TTL.
    """
    appointment_id = appointment.id
    store_id = appointment.store_id
    starts_at = appointment.starts_at
    await db.execute(
        delete(PromotionRedemption).where(
            PromotionRedemption.appointment_id == appointment_id
        )
    )
    await db.execute(delete(Payment).where(Payment.appointment_id == appointment_id))
    await db.execute(delete(Appointment).where(Appointment.id == appointment_id))
    await db.commit()
    # Best-effort: la compensacion en base ya quedo commiteada. Un Redis caido
    # aca no puede tapar el 502/503 del llamador ni saltear la liberacion de
    # la idempotencia; en el peor caso el slot se ve ocupado hasta el TTL.
    try:
        await invalidate_availability(redis, store_id, starts_at)
    except RedisError as exc:
        logger.warning(
            "revert_booking_cache_invalidation_failed",
            appointment_id=appointment_id,
            error_type=type(exc).__name__,
        )


# Regla 20: la reserva es anonima y el texto de estas excepciones puede traer
# hasta 400 caracteres del cuerpo que devolvio Mercado Pago (o el nombre del
# breaker). Afuera sale un mensaje fijo por caso; al log, solo el tipo y el
# status de MP si lo hay.


def _payment_provider_unavailable(exc: Exception) -> AppException:
    logger.warning(
        "public_booking_payment_provider_unavailable", error_type=type(exc).__name__
    )
    return AppException(
        message="Proveedor de pagos temporalmente no disponible",
        http_status=status.HTTP_503_SERVICE_UNAVAILABLE,
        error_code="PAYMENT_PROVIDER_UNAVAILABLE",
    )


def _payment_link_failed(exc: Exception) -> AppException:
    if isinstance(exc, PaymentGatewayNotConnectedError):
        # Precondicion de la tienda, no una falla del proveedor (SEG-04).
        logger.info(
            "public_booking_gateway_not_connected", error_type=type(exc).__name__
        )
        return AppException(
            message="Este negocio no tiene el cobro online disponible en este momento",
            http_status=status.HTTP_409_CONFLICT,
            error_code="PAYMENT_GATEWAY_NOT_CONNECTED",
        )
    logger.warning(
        "public_booking_payment_link_failed",
        error_type=type(exc).__name__,
        provider_status=getattr(exc, "status_code", None),
    )
    return AppException(
        message="No se pudo iniciar el cobro online",
        http_status=status.HTTP_502_BAD_GATEWAY,
        error_code="PAYMENT_LINK_CREATION_FAILED",
    )


def _booking_contact_email(data: PublicBookingCreate, store_id: str) -> str:
    """El email de ESTA reserva (snapshot del turno), nunca el de la ficha.

    Sin email es el tecnico ``.noreply``, aunque el telefono ya tenga una
    ficha con un email real: un telefono sin OTP no es de nadie, y caer al
    email de la ficha mandaba "reserva registrada", confirmaciones y
    recordatorios al buzon del cliente real por una reserva que pudo hacer
    cualquiera (revision de #191, 2026-10-16). La ficha no se toca.
    """
    if data.client_email:
        return str(data.client_email)
    return technical_client_email(data.client_phone, store_id)


def _require_email_for_otp_booking(data: PublicBookingCreate) -> None:
    """Con ``otp_booking`` el email es obligatorio (propuesta por Mateo,
    adoptada por el dueño el 2026-10-17, D-20261016-01): el codigo sale SOLO por email, asi
    que sin email no hay forma de verificar. En el resto de las tiendas es
    opcional. Corre antes del gate de OTP y antes de escribir nada."""
    if data.client_email is None:
        raise AppException(
            message=PUBLIC_BOOKING_EMAIL_REQUIRED,
            http_status=status.HTTP_422_UNPROCESSABLE_CONTENT,
            error_code="CLIENT_EMAIL_REQUIRED",
        )


# ---------------------------------------------------------------------------
# Alta publica
# ---------------------------------------------------------------------------


@dataclass
class _BookingRequest:
    """Todo lo que se resuelve ANTES de escribir (sin locks tomados)."""

    store: Store
    store_id: str
    service: Service
    starts_at_utc: datetime
    contact_verified: bool
    custom_fields: dict[str, str]
    base_price: Decimal
    # Lo que congela el turno: la promo aplicada al TOTAL (servicio +
    # adicionales; decision de Mateo, 2026-10-15). Sin promo, la suma.
    total_price: Decimal
    history: ClientHistory
    deposit: DepositDecision
    # Por donde se cobra la sena (``deposit_channels``); None: no se cobra.
    deposit_channel: DepositChannel | None
    # Adicionales cotizados contra el catalogo vigente (suman precio).
    addons: AddonsQuote = NO_ADDONS
    # Los demas servicios del turno (decision de Mateo, 2026-10-16) y lo que
    # congela de ellos; vacios en la reserva de siempre.
    extra_services: tuple[Service, ...] = ()
    extras: ExtraServices = NO_EXTRA_SERVICES
    # El servicio cuya regla de sena dio el maximo (None: ninguno pide).
    deposit_rule_service: Service | None = None

    @property
    def gross_price(self) -> Decimal:
        """Servicios + adicionales, antes de la promo."""
        return gross_total(self.base_price, self.extras, self.addons)

    @property
    def services(self) -> tuple[Service, ...]:
        """El principal y los extras, en el orden elegido."""
        return (self.service, *self.extra_services)

    @property
    def payment_required(self) -> bool:
        """El turno nace ``pending_payment`` con un cobro vivo: por MP o por
        WhatsApp, la misma retencion."""
        return self.deposit_channel is not None


@dataclass
class _Booking:
    """Lo que dejo escrito el savepoint del alta."""

    appointment: Appointment
    service: Service
    staff: Staff
    payment: Payment | None
    promotion_quote: PromotionQuote | None


class PublicBookingService:
    """Casos de uso del portal que escriben. Se instancia por request."""

    def __init__(self, db: AsyncSession, cache: Redis) -> None:
        self.db = db
        self.cache = cache
        self.repo = PublicRepository(db)

    async def book(
        self,
        data: PublicBookingCreate,
        idempotency_key: str,
        *,
        client_token: str | None = None,
        client_ip: str | None = None,
    ) -> PublicBookingResponse:
        """Reserva desde el portal. El llamador maneja la idempotencia.

        Commit del alta -> invalidacion -> link de MP (fuera de la
        transaccion, con compensacion) -> cupo diario de la IP -> encolado
        del mail -> respuesta -> cierre de la entrada de lista de espera
        (best-effort). ``client_ip`` (la del router, nunca persistida) activa
        la cuota diaria por IP y tienda; sin ella no se aplica.
        """
        # Antes de tocar la base y la cuota: la trampa para bots (S4) y una
        # version vieja de los terminos (PV-09).
        reject_bot_submission(data)
        check_accepted_versions(data.terms_version, data.privacy_version)
        service, store = await self._resolve_store_and_service(data)
        if client_ip is not None:
            await require_daily_booking_quota(store.id, client_ip)
        # Varios servicios en un turno (2026-10-16): flag, tope, 404 neutro y
        # duracion, antes de cualquier otra lectura. Sin extras, nada.
        extra_services = await resolve_extra_services(
            self.repo, store, service, data.extra_service_ids
        )
        request = await self._resolve_request(
            data, service, store, client_token, extra_services
        )
        booking = await self._persist(data, request, idempotency_key)

        await self.db.commit()
        # El cupo dejo de estar libre: la disponibilidad publica lo refleja ya
        # (antes la reserva publica no invalidaba nada y el slot seguia
        # "available" hasta cinco minutos).
        await invalidate_availability(
            self.cache, request.store_id, booking.appointment.starts_at
        )
        await self._attach_payment_link(request, booking)
        # La reserva quedo hecha (con su link, si cobra): recien ahora gasta
        # el cupo diario de la IP.
        if client_ip is not None:
            await consume_daily_booking_quota(request.store_id, client_ip)
        # El encolado del mail (F2-01: hasta 2 s de publish en un hilo; el
        # SMTP lo hace el worker) corre sin transaccion: el commit de
        # TenantSession deja otra abierta al reaplicar el contexto (F1-05,
        # R8-05; patron de AUD2-B2-08). No hay nada pendiente: esto solo la
        # cierra, y el contexto vuelve antes de la lista de espera.
        await AsyncSession.commit(self.db)
        try:
            await self._notify_client(request, booking)
        finally:
            await _apply_tenant_context(self.db)
        response = _booking_response(data, request, booking)
        await self._close_waitlist_entry(data, request, booking)
        return response

    async def _resolve_store_and_service(
        self, data: PublicBookingCreate
    ) -> tuple[Service, Store]:
        service = await self.repo.get_service_by_public_id(data.service_id)
        if not service:
            raise ServiceNotFoundException(identifier=data.service_id)

        if data.store_public_id:
            store = await self.repo.get_store_by_public_id(data.store_public_id)
            if not store:
                raise StoreNotFoundException(identifier=data.store_public_id)
            if service.store_id != store.id:
                raise ServiceNotFoundException(identifier=data.service_id)
        else:
            store = await self.repo.get_store_by_id(service.store_id)
            if not store:
                raise StoreNotFoundException(identifier=str(service.store_id))
        # Tienda suspendida: no toma reservas nuevas (B1-06); cancelar y
        # reprogramar las ya tomadas sigue.
        await reject_new_public_business_when_suspended(self.db, store)
        return service, store

    @staticmethod
    def _require_notice(data: PublicBookingCreate, store: Store) -> datetime:
        """El inicio en UTC, o 409 si cae dentro de la antelacion minima.

        El flujo admin ya la validaba, pero el booking publico solo la
        aplicaba al *mostrar* slots, no al crearlos: un POST directo podia
        agendar en el pasado o dentro de la ventana bloqueada.
        """
        notice_hours = getattr(store, "min_booking_notice_hours", 2) or 0
        starts_at_utc = (
            data.starts_at
            if data.starts_at.tzinfo
            else data.starts_at.replace(tzinfo=timezone.utc)
        )
        if starts_at_utc < datetime.now(timezone.utc) + timedelta(hours=notice_hours):
            raise BookingNoticeException(notice_hours)
        return starts_at_utc

    async def _resolve_request(
        self,
        data: PublicBookingCreate,
        service: Service,
        store: Store,
        client_token: str | None,
        extra_services: tuple[Service, ...] = (),
    ) -> _BookingRequest:
        """Antelacion, OTP, campos extra, precio y sena: todo antes de escribir."""
        starts_at_utc = self._require_notice(data, store)
        if not within_booking_horizon(starts_at_utc):
            raise booking_horizon_exceeded()
        contact_verified = await self._contact_verified(data, store, client_token)
        custom_fields = validate_custom_fields(store, data.custom_fields)
        base_price = Decimal(str(service.price or 0))
        extras = price_extra_services(extra_services)
        addons = await quote_addons(
            self.db, service, _addon_choices(data.addons), extra_services
        )
        total_price = await self._discounted_total(
            data, service, store, gross_total(base_price, extras, addons)
        )
        services = (service, *extra_services)
        # Los canales solo se consultan para una sena obligatoria.
        channels = await deposit_channels_for(
            self.db, store, deposit_mode=selection_deposit_mode(services)
        )
        # Mismo criterio que el preview: un telefono sin CONTACTO verificado
        # no trae el historial de nadie, ni para mostrar ni para cobrar. Si
        # no, quien tipea el telefono de otro hereda (o le carga) sus
        # recargos. Una sola consulta agregada, antes del lock.
        history = (
            await self.repo.get_client_history(store.id, data.client_phone)
            if contact_verified
            else UNKNOWN_HISTORY
        )
        deposit, deposit_channel = self._decide_deposit(
            data,
            store=store,
            services=services,
            channels=channels,
            starts_at_utc=starts_at_utc,
            total_price=total_price,
            history=history,
        )
        return _BookingRequest(
            store=store,
            store_id=store.id,
            service=service,
            starts_at_utc=starts_at_utc,
            contact_verified=contact_verified,
            custom_fields=custom_fields,
            base_price=base_price,
            total_price=total_price,
            history=history,
            deposit=deposit.decision,
            deposit_channel=deposit_channel,
            addons=addons,
            extra_services=extra_services,
            extras=extras,
            deposit_rule_service=deposit.rule_service,
        )

    async def replay_booking(
        self,
        reference: OperationReference,
        data: PublicBookingCreate,
        idempotency_key: str,
        *,
        request: str,
        client_token: str | None,
    ) -> PublicBookingResponse:
        """La respuesta de una reserva ya hecha, armada con el estado de hoy.

        No escribe nada. La reserva es anonima: el telefono tiene que seguir
        siendo del titular del turno (una ficha anonimizada ya no lo tiene) y
        el OTP se exige como al reservar (#415).
        """
        appointment, client = await self._owned_appointment(
            reference.public_id, data.client_phone
        )
        store = await self.repo.get_store_by_id(appointment.store_id)
        if store and is_store_feature_enabled(store.feature_flags, "otp_booking"):
            await self._require_booking_otp(
                OtpService(self.db), store.id, data.client_phone, client_token
            )
        require_same_operation(
            reference,
            appointment,
            subject_id=client.id,
            request=request,
            idempotency_key=idempotency_key,
            starts_at=data.starts_at,
        )
        service, staff = await self._service_and_staff(appointment)
        payment = await self.db.scalar(
            select(Payment).where(
                Payment.appointment_id == appointment.id,
                Payment.store_id == appointment.store_id,
            )
        )
        redemption = await self.db.scalar(
            select(PromotionRedemption).where(
                PromotionRedemption.appointment_id == appointment.id,
                PromotionRedemption.store_id == appointment.store_id,
            )
        )
        return _replayed_booking_response(
            data,
            appointment,
            service,
            staff,
            payment,
            redemption,
            # Una entrada vieja no prueba que el pedido sea el mismo: las
            # respuestas guardadas no salen, vuelve lo que tipeo quien pide.
            custom_fields=(
                appointment.intake_answers or {}
                if reference.request
                else data.custom_fields
            ),
        )

    async def replay_reschedule(
        self,
        reference: OperationReference,
        data: ClientRescheduleRequest,
        *,
        request: str,
        client_token: str | None,
    ) -> PublicBookingResponse:
        """La respuesta de una reprogramacion ya hecha: titularidad y OTP de
        hoy, como la primera vez (#415). No escribe nada."""
        appointment, client = await self._owned_appointment(
            reference.public_id, data.phone
        )
        await require_recent_client_otp(
            self.db,
            store_id=appointment.store_id,
            phone=data.phone,
            client_token=client_token,
        )
        require_same_operation(
            reference,
            appointment,
            subject_id=client.id,
            request=request,
            idempotency_key=data.idempotency_key,
            starts_at=data.new_starts_at,
        )
        service, staff = await self._service_and_staff(appointment)
        return _self_service_response(appointment, service, staff, client, data.phone)

    async def _owned_appointment(
        self, public_id: str, phone: str, *, lock: bool = False
    ) -> tuple[Appointment, User]:
        """El turno, solo si ``phone`` es el de su titular (403 si no)."""
        query = select(Appointment).where(Appointment.id == public_id)
        appointment = await self.db.scalar(query.with_for_update() if lock else query)
        if not appointment:
            raise AppointmentNotFoundException(public_id=public_id)

        client = await self.repo.get_client_by_phone(appointment.store_id, phone)
        if not client or client.id != appointment.client_id:
            raise PermissionDeniedException(
                action="El teléfono no coincide con el titular del turno"
            )
        return appointment, client

    async def _contact_verified(
        self, data: PublicBookingCreate, store: Store, client_token: str | None
    ) -> bool:
        """Gate de OTP de la tienda (``otp_booking``) y si el contacto esta
        verificado (para traer el historial de la sena).

        Un OTP prueba posesion de un EMAIL, no del telefono. El gate de
        reserva NO recibe ningun email del request: `client_email` es
        opcional y en el wizard publico es un campo distinto del email del
        codigo, asi que exigir que coincidan trababa reservas legitimas sin
        aportar seguridad (quien ataca controla los dos campos). La garantia
        esta en el despacho: si el telefono tiene ficha con email entregable,
        el codigo va a ESE buzon. La ramificacion vive en el servicio.
        2026-09-20.
        Una instancia para el request: recuerda la ficha y el veredicto, y
        el gate y el contacto verificado no vuelven a preguntar (F3-03).
        Los dos exigen ademas el token de quien verifico (2026-10-14): sin
        el, la verificacion de otro abria su historial para la sena.
        """
        otp_service = OtpService(self.db)
        if is_store_feature_enabled(store.feature_flags, "otp_booking"):
            # Sin email no hay codigo: 422 antes del gate y de escribir (#191).
            _require_email_for_otp_booking(data)
            await self._require_booking_otp(
                otp_service, store.id, data.client_phone, client_token
            )
        return await otp_service.is_self_service_allowed(
            store_id=store.id,
            phone=data.client_phone,
            client_token=client_token,
        )

    @staticmethod
    async def _require_booking_otp(
        otp_service: OtpService, store_id: str, phone: str, client_token: str | None
    ) -> None:
        if await otp_service.may_book(
            store_id=store_id, phone=phone, client_token=client_token
        ):
            return
        # El motivo se resuelve SOLO en el camino de rechazo y va al log del
        # servidor: antes los 403 de OTP salian sin ninguna traza (`main.py`
        # no loguea `AppException`), asi que un cliente legitimo trabado era
        # un ticket sin datos.
        logger.warning(
            "otp_booking_denied",
            store_id=store_id,
            phone=mask_phone(phone),
            reason=await otp_service.booking_reason(
                store_id=store_id, phone=phone, client_token=client_token
            ),
        )
        raise OTPException(
            message="Se requiere validar OTP antes de reservar",
            error_code="OTP_VERIFICATION_REQUIRED",
            http_status=status.HTTP_403_FORBIDDEN,
        )

    async def _discounted_total(
        self,
        data: PublicBookingCreate,
        service: Service,
        store: Store,
        gross_price: Decimal,
    ) -> Decimal:
        """La promo sobre el total (servicio + adicionales), con la misma
        funcion que los previews (``quote_promotion``)."""
        if not data.promotion_code:
            return gross_price
        _promotion, preview_quote, preview_error = await quote_promotion(
            self.db,
            store_id=store.id,
            service=service,
            code=data.promotion_code,
            base_amount=gross_price,
        )
        if not preview_quote:
            raise ValidationException(preview_error or "Promocion invalida")
        return preview_quote.final_amount

    @staticmethod
    def _decide_deposit(
        data: PublicBookingCreate,
        *,
        store: Store,
        services: tuple[Service, ...],
        channels: DepositChannels,
        starts_at_utc: datetime,
        total_price: Decimal,
        history: ClientHistory,
    ) -> tuple[SelectionDeposit, DepositChannel | None]:
        # La regla de sena se evalua UNA vez (misma antelacion, mismo
        # historial) y el resultado viaja hasta el pago y la respuesta. Antes
        # se recalculaba tres veces con `now` distinto. Sobre el TOTAL con la
        # promo (servicio + adicionales, decision de Mateo 2026-10-15), con la
        # regla mas alta entre los servicios del turno (2026-10-16).
        deposit = decide_selection(
            services,
            store,
            price=total_price,
            starts_at=starts_at_utc,
            history=history,
        )
        try:
            deposit_channel = resolve_deposit_channel(
                data.payment_method,
                channels=channels,
                deposit_amount=deposit.decision.amount,
                deposit_mode=selection_deposit_mode(services),
                allow_manual_coordination=store.allow_manual_coordination,
                # Un turno lejano con sena obligatoria solo se cobra por MP
                # (decision de Mateo, 2026-10-20): 422 antes de escribir.
                far_booking=is_far_booking(starts_at_utc),
            )
        except DepositChannelUnavailableError:
            # El 409 es neutro y el dueno no lo ve: queda rastro con ids.
            report_deposit_channel_unavailable(
                store_id=store.id, service_id=services[0].id
            )
            raise
        except FarBookingUnavailableError:
            # Igual el 422 de la reserva lejana sin MP (revision de la PR #236).
            report_far_booking_unavailable(store_id=store.id, service_id=services[0].id)
            raise
        return deposit, deposit_channel

    async def _persist(
        self,
        data: PublicBookingCreate,
        request: _BookingRequest,
        idempotency_key: str,
    ) -> _Booking:
        """Savepoint del alta; traduce los errores de dominio a HTTP."""
        try:
            async with self.db.begin_nested():
                return await self._write_booking(data, request, idempotency_key)
        except StaffCannotPerformSelection:
            raise AppException(
                message="El profesional elegido no hace todos los servicios elegidos",
                http_status=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="STAFF_CANNOT_PERFORM_SELECTION",
            )
        except ValueError as exc:
            raise AppException(
                message=str(exc), http_status=409, error_code="APPOINTMENT_CONFLICT"
            )
        except CircuitBreakerOpenError as exc:
            raise _payment_provider_unavailable(exc)
        except RuntimeError as exc:
            raise _payment_link_failed(exc)

    async def _write_booking(
        self,
        data: PublicBookingCreate,
        request: _BookingRequest,
        idempotency_key: str,
    ) -> _Booking:
        store_id = request.store_id
        client, created = await self.repo.get_or_create_client_locked(
            store_id=store_id,
            phone=data.client_phone,
            name=data.client_name,
            email=data.client_email,
        )
        # Tope por telefono (S2): la ficha se lockea ANTES que el profesional
        # (orden cliente -> profesional, ver el repositorio) y el conteo corre
        # bajo ese lock, asi dos altas simultaneas no pasan las dos. Una ficha
        # recien creada no tiene turnos: no se cuenta.
        if (
            not created
            and await self.repo.count_future_bookings(
                store_id, client.id, datetime.now(timezone.utc)
            )
            >= MAX_FUTURE_BOOKINGS_PER_PHONE
        ):
            raise too_many_future_bookings()
        # Toma el FOR UPDATE del profesional antes de leer disponibilidad
        # (regla 4) y aplica el buffer de la tienda. El servicio ya resuelto
        # viaja (F3-03), y la retencion del slot y el consentimiento van en el
        # INSERT del turno.
        appointment, service, staff = await self.repo.create_appointment(
            booked_via=BOOKED_VIA_PORTAL,
            store_id=store_id,
            service_public_id=data.service_id,
            service=request.service,
            staff_public_id=data.staff_id,
            starts_at=data.starts_at,
            client=client,
            notes=data.notes,
            intake_answers=request.custom_fields,
            idempotency_key=idempotency_key,
            # Sin cobro nace confirmado (decision de Mateo, 2026-10-20): no
            # hay nada que esperar, y el ``pending`` de antes lo levantaba el
            # job de expiracion a la hora del turno si nadie lo confirmaba.
            initial_status=(
                AppointmentStatus.PENDING_PAYMENT.value
                if request.payment_required
                else AppointmentStatus.CONFIRMED.value
            ),
            buffer_minutes=request.store.buffer_minutes or 0,
            # El total congelado: servicio + adicionales, con la promo.
            price_amount=request.total_price,
            client_email=_booking_contact_email(data, store_id),
            # Un turno esperando la seña retiene el slot hasta su plazo de pago
            # (por MP una ventana corta, por WhatsApp hasta 2 h antes): si no
            # se paga, el horario vuelve a estar libre. Sin seña nace
            # confirmado y sin retencion que vencer (como el alta del panel).
            expires_at=(
                deposit_hold_deadline(request.deposit_channel, request.starts_at_utc)
                if request.deposit_channel is not None
                else None
            ),
            # El schema ya exige accepts_terms (PV-09): todo turno publico nace
            # con el instante del consentimiento, y con las versiones aceptadas
            # si el portal las mando (``book`` ya las valido).
            terms_accepted_at=datetime.now(timezone.utc),
            accepted_versions=AcceptedVersions(
                data.terms_version, data.privacy_version
            ),
            addons_amount=request.addons.total,
            addons_snapshot=request.addons.snapshot(),
            extra_services=ExtraServicesForBooking(
                request.extra_services, request.extras
            ),
        )
        promotion_quote = await self._redeem_promotion_code(
            data, store_id, appointment, client, service, request.gross_price
        )
        booking = _Booking(appointment, service, staff, None, promotion_quote)
        if request.payment_required:
            booking.payment = await self._create_pending_payment(request, booking)
        self._notify_owner_of_booking(data, request, booking)
        return booking

    def _notify_owner_of_booking(
        self, data: PublicBookingCreate, request: _BookingRequest, booking: _Booking
    ) -> None:
        """Aviso al dueno por el outbox, en la transaccion del alta.

        A MP lo acredita el webhook (su aviso es ``payment.approved``). Una
        sena por WhatsApp espera que la tienda la confirme desde Cobros. Sin
        cobro el turno ya nacio confirmado (decision de Mateo, 2026-10-20): el
        aviso es informativo y no le pide confirmar nada.
        """
        if request.deposit_channel == "mercadopago":
            return
        service_name = service_label(
            booking.service.name,
            booking.appointment.addons_snapshot,
            booking.appointment.extra_services_snapshot,
        )
        if request.deposit_channel is None:
            self.db.add(
                _booked_online_message(
                    booking.appointment,
                    client_name=data.client_name,
                    service_name=service_name,
                )
            )
            return
        self.db.add(
            _pending_confirmation_message(
                booking.appointment,
                client_name=data.client_name,
                service_name=service_name,
                deposit=booking.payment,
            )
        )

    async def _redeem_promotion_code(
        self,
        data: PublicBookingCreate,
        store_id: str,
        appointment: Appointment,
        client: User,
        service: Service,
        gross_price: Decimal,
    ) -> PromotionQuote | None:
        """Canje del codigo de promocion dentro del alta (regla 29: extraido
        de ``_write_booking``), sobre el total con adicionales."""
        if not data.promotion_code:
            return None
        try:
            return await redeem_promotion(
                self.db,
                store_id=store_id,
                appointment_id=appointment.id,
                client=client,
                service=service,
                code=data.promotion_code,
                base_amount=gross_price,
            )
        except ValueError as exc:
            raise ValidationException(str(exc))

    async def _create_pending_payment(
        self, request: _BookingRequest, booking: _Booking
    ) -> Payment:
        # Misma regla (antelacion e historial), dos precios: el total sin
        # promo para mostrar el descuento y el total con promo para cobrar. Los
        # dos incluyen los adicionales: la promo se aplica al total (decision
        # de Mateo, 2026-10-15).
        service, quote = booking.service, booking.promotion_quote
        addons_total = request.addons.total
        payable_before_discount = decide_selection(
            request.services,
            request.store,
            price=request.gross_price,
            starts_at=request.starts_at_utc,
            history=request.history,
        ).decision.amount
        final_decision = (
            decide_selection(
                request.services,
                request.store,
                price=quote.final_amount,
                starts_at=request.starts_at_utc,
                history=request.history,
            ).decision
            if quote
            else request.deposit
        )
        payable_after_discount = final_decision.amount
        # El snapshot dice sobre que total se calculo la sena.
        deposit_rule = (
            final_decision.snapshot()
            | {
                "price": str(booking.appointment.price_amount),
                "addons_amount": str(addons_total),
            }
            | _selection_rule_snapshot(request)
        )
        # Dentro de la transaccion (que sostiene el lock FOR UPDATE del staff)
        # solo se crea el Payment PENDING con link placeholder: la llamada HTTP
        # a Mercado Pago se hace DESPUES del commit, con el lock ya soltado,
        # para no serializar reservas ni agotar el pool ante latencia de MP.
        return await ensure_payment_preference(
            self.db,
            appointment=booking.appointment,
            service=service,
            store_id=request.store_id,
            amount_override=payable_after_discount,
            original_amount=payable_before_discount,
            discount_amount=max(
                Decimal("0.00"), payable_before_discount - payable_after_discount
            ),
            promotion_code=quote.code if quote else None,
            create_provider_link=False,
            deposit_rule=deposit_rule,
            provider=provider_for(request.deposit_channel or "mercadopago"),
        )

    async def _attach_payment_link(
        self, request: _BookingRequest, booking: _Booking
    ) -> None:
        """Link real de MP, ya fuera de la transaccion y sin el lock (regla 5).

        Si MP falla se compensa: turno, pago y canje se borran y se invalida
        la disponibilidad (B1-10); el llamador libera la idempotencia. Si MP
        llego a crear la preferencia (respuesta sin link de checkout), se
        manda a vencer despues de la compensacion, como en el panel.
        """
        payment = booking.payment
        # Una sena por WhatsApp no tiene link: la confirma la tienda a mano.
        if request.deposit_channel != "mercadopago" or payment is None:
            return
        # Leidos antes: la compensacion borra el turno y el cobro.
        payment_id, appointment_id = payment.id, booking.appointment.id
        try:
            # Presupuesto total de la cadena de MP (F1-04): agotarlo es
            # MercadoPagoAPIError(transient=True) y se compensa como cualquier
            # fallo del proveedor, antes de que nginx corte con un 504 y el
            # cliente reintente contra una reserva ya commiteada.
            with mercadopago_budget(settings.MERCADOPAGO_REQUEST_BUDGET_SECONDS):
                await ensure_payment_preference(
                    self.db,
                    appointment=booking.appointment,
                    service=booking.service,
                    store_id=request.store_id,
                    amount_override=payment.amount,
                    original_amount=payment.original_amount,
                    discount_amount=payment.discount_amount,
                    promotion_code=payment.promotion_code,
                    create_provider_link=True,
                )
            await self.db.commit()
        except CircuitBreakerOpenError as exc:
            await revert_failed_booking(self.db, self.cache, booking.appointment)
            raise _payment_provider_unavailable(exc)
        except (MercadoPagoAPIError, RuntimeError, TimeoutError) as exc:
            # MercadoPagoAPIError es RuntimeError; se nombra porque es EL caso.
            # TimeoutError por si un tope ajeno al presupuesto corta la red:
            # antes no era RuntimeError y el turno quedaba retenido sin link.
            await revert_failed_booking(self.db, self.cache, booking.appointment)
            if isinstance(exc, ProviderPreferenceWithoutLinkError):
                await expire_unsealed_preference(
                    self.db,
                    store_id=request.store_id,
                    appointment_id=appointment_id,
                    payment_id=payment_id,
                    preference_id=exc.preference_id,
                )
            raise _payment_link_failed(exc)

    async def _notify_client(self, request: _BookingRequest, booking: _Booking) -> None:
        # Aviso al cliente por mail (best-effort, fuera de la transaccion).
        # Antes la condicion exigia CONFIRMED y el turno nace PENDING o
        # PENDING_PAYMENT: nunca salia nada. Ahora "reserva registrada" al
        # crear, y "turno confirmado" solo si ya nacio confirmado.
        # F2-01 (R1-04, 2026-09-24): se ENCOLA y lo manda el worker; el 201
        # esperaba al SMTP. Un email tecnico no se encola.
        appointment = booking.appointment
        if not is_deliverable_email(appointment.client_email):
            return
        if appointment.status == AppointmentStatus.CONFIRMED.value:
            await enqueue_confirmation_email(
                store_id=request.store_id, appointment_id=appointment.id
            )
        else:
            await enqueue_registration_email(
                store_id=request.store_id, appointment_id=appointment.id
            )

    async def _close_waitlist_entry(
        self, data: PublicBookingCreate, request: _BookingRequest, booking: _Booking
    ) -> None:
        # Recien con el turno firme (incluido el link de pago) se cierra la
        # entrada de lista de espera: cerrarla antes la perdia si el link de
        # Mercado Pago fallaba y el turno se revertia. Best-effort: no puede
        # deshacer una reserva ya hecha.
        try:
            if await mark_booked(
                self.db,
                store_id=request.store_id,
                client_phone=data.client_phone,
                service_id=booking.service.id,
                starts_at=booking.appointment.starts_at,
            ):
                await self.db.commit()
        except Exception as exc:
            await self.db.rollback()
            logger.warning("waitlist_mark_booked_failed", error_type=type(exc).__name__)

    # ------------------------------------------------------------------
    # Autogestion del cliente
    # ------------------------------------------------------------------

    async def cancel_by_client(
        self, public_id: str, data: ClientCancelRequest, client_token: str | None
    ) -> PublicBookingResponse:
        """El cliente cancela su turno: commit -> invalidacion -> respuesta."""
        appointment, client = await self._lock_client_appointment(
            public_id, data.phone, client_token
        )
        # Ya cancelado: 409 como el panel, sin republicar el cupo ni avisar
        # otra vez al dueno (revision de perf/f4-pay, 2026-09-25).
        reject_already_cancelled(appointment)
        # Cobro vivo (solo lo suelta release(), que vence antes la preferencia
        # en MP) y ventana de la tienda: las mismas reglas que el flag
        # ``can_cancel`` del historial.
        denial = client_cancel_denial(
            appointment,
            cancellation_hours=await self._cancellation_hours(appointment.store_id),
            live_charge_provider=await self._live_charge_provider(appointment),
        )
        if denial is not None:
            raise denial

        appointment.apply_status_transition(AppointmentStatus.CANCELLED)
        # Una sena por WhatsApp pendiente vence por el grafo: sin link que
        # vencer en MP (placeholder) ni ``payment.preference.expire``.
        expire_live_charge(
            self.db,
            await self._lock_payment(appointment),
            reason="client_cancel",
        )
        publish_slot_released(
            self.db,
            store_id=appointment.store_id,
            staff_id=appointment.staff_id,
            service_id=appointment.service_id,
            appointment_id=appointment.id,
            starts_at=appointment.starts_at,
            ends_at=appointment.ends_at,
            reason="client_cancelled",
        )
        service = await self._notify_owner_of_cancellation(
            appointment, client, data.reason
        )
        await self.db.commit()
        await self.db.refresh(appointment)

        await invalidate_availability(
            self.cache, appointment.store_id, appointment.starts_at
        )
        stf_res = await self.db.execute(
            select(Staff).where(Staff.id == appointment.staff_id)
        )
        return _self_service_response(
            appointment, service, stf_res.scalar_one_or_none(), client, data.phone
        )

    async def reschedule_by_client(
        self, public_id: str, data: ClientRescheduleRequest, client_token: str | None
    ) -> PublicBookingResponse:
        """Reprograma: cancela el original y crea el nuevo en un savepoint.

        El llamador maneja la idempotencia (reserva, liberacion y replay).
        """
        original, client = await self._lock_client_appointment(
            public_id, data.phone, client_token
        )
        # Un turno terminal no se reprograma (ni vuelve a la vida).
        reject_inactive(original)
        # Reprogramar cancela el turno original: le corresponden los mismos
        # guards que a cancelar, incluida la ventana de la tienda (AUD2-B1-02).
        # Sin ella, a quien se le paso la hora de cancelar le alcanzaba con
        # mover el turno a una fecha lejana para liberar el horario igual.
        # Y un turno con pago acreditado no se mueve desde el cliente. Las
        # mismas reglas que el flag ``can_reschedule`` del historial.
        live_charge_provider = await self._live_charge_provider(original)
        denial = client_reschedule_denial(
            original,
            cancellation_hours=await self._cancellation_hours(original.store_id),
            paid=bool(await self.repo.paid_appointment_ids([original.id])),
            live_charge_provider=live_charge_provider,
        )
        if denial is not None:
            raise denial
        # Hasta hoy + 120 dias, o hasta el dia del inicio actual si es mas
        # tarde: un turno que la tienda cargo mas alla se sigue moviendo.
        if not within_booking_horizon(
            data.new_starts_at, keep_up_to=original.starts_at
        ):
            raise booking_horizon_exceeded()
        if live_charge_provider == PAYMENT_PROVIDER_MANUAL and is_far_booking(
            data.new_starts_at
        ):
            # La sena por WhatsApp no viaja a un turno lejano (decision de
            # Mateo, 2026-10-20): ahi solo se cobra por MP, y la autogestion no
            # cambia el canal. 422 antes de escribir nada.
            raise FarBookingRequiresMercadoPagoError(FAR_WHATSAPP_RESCHEDULE_DENIED)
        service, staff = await self._service_and_staff(original)
        # Duracion del principal de hoy + la de los extras congelados (decision
        # de Mateo, 2026-10-16): el turno movido conserva sus servicios.
        new_ends_at = data.new_starts_at + timedelta(
            minutes=rescheduled_duration(service, original)
        )
        await self._check_new_slot(original, staff, data.new_starts_at, new_ends_at)
        # Una sena por WhatsApp pendiente se muda con el turno: lockeada
        # despues del turno (regla 7) y con el plazo recalculado.
        sena = (
            await self._lock_payment(original)
            if live_charge_provider == PAYMENT_PROVIDER_MANUAL
            else None
        )

        # El estado se lee ANTES de cancelar el original: la copia lo conserva
        # (AUD2-B1-14) y ``apply_status_transition`` ya lo habria pisado.
        estado_previo = original.status
        async with self.db.begin_nested():
            original.apply_status_transition(AppointmentStatus.CANCELLED)
            publish_slot_released(
                self.db,
                store_id=original.store_id,
                staff_id=original.staff_id,
                service_id=original.service_id,
                appointment_id=original.id,
                starts_at=original.starts_at,
                ends_at=original.ends_at,
                reason="client_rescheduled",
            )
            new_appointment = _rescheduled_copy(
                original, client, service, data, new_ends_at, estado_previo, sena
            )
            self.db.add(new_appointment)
            await self.db.flush()
            if sena is not None:
                self._move_whatsapp_deposit(sena, new_appointment, client, service)

        await self.db.commit()
        await self.db.refresh(new_appointment)

        await invalidate_availability(
            self.cache, original.store_id, original.starts_at, data.new_starts_at
        )
        return _self_service_response(
            new_appointment, service, staff, client, data.phone
        )

    async def _lock_client_appointment(
        self, public_id: str, phone: str, client_token: str | None
    ) -> tuple[Appointment, User]:
        """Lock del turno (TOCTOU), titularidad y OTP, en ese orden.

        Titularidad + OTP ANTES de cualquier chequeo que revele estado del
        turno: sin esto, quien solo conozca el public_id sabria si esta
        esperando pago (fuga menor de estado).
        """
        appointment, client = await self._owned_appointment(public_id, phone, lock=True)
        await require_recent_client_otp(
            self.db,
            store_id=appointment.store_id,
            phone=phone,
            client_token=client_token,
        )
        return appointment, client

    async def _cancellation_hours(self, store_id: str) -> int:
        """Ventana de cancelacion de la tienda (2 h si no se encuentra)."""
        store = await self.repo.get_store_by_id(store_id)
        return getattr(store, "cancellation_hours", 2) if store else 2

    async def _live_charge_provider(self, appointment: Appointment) -> str | None:
        """Proveedor del cobro vivo del turno (ya lockeado), o None."""
        return await PaymentRepository(self.db).live_charge_provider(
            appointment.id, appointment.store_id
        )

    async def _lock_payment(self, appointment: Appointment) -> Payment | None:
        """El cobro del turno con ``FOR UPDATE``, despues del turno (regla 7)."""
        return await PaymentRepository(self.db).get_by_appointment_locked(
            appointment.id, appointment.store_id
        )

    def _move_whatsapp_deposit(
        self,
        sena: Payment,
        new_appointment: Appointment,
        client: User,
        service: Service,
    ) -> None:
        """La sena por WhatsApp pasa al turno nuevo (``carry_manual_deposit``)
        y el dueno recibe el aviso con el plazo nuevo: el anterior ya no vale.
        """
        nueva = carry_manual_deposit(self.db, sena, new_appointment)
        self.db.add(
            _pending_confirmation_message(
                new_appointment,
                client_name=client.full_name or "Un cliente",
                service_name=service_label(
                    service.name,
                    new_appointment.addons_snapshot,
                    new_appointment.extra_services_snapshot,
                ),
                deposit=nueva,
            )
        )

    async def _notify_owner_of_cancellation(
        self, appointment: Appointment, client: User, reason: str | None
    ) -> Service | None:
        """Aviso al duenio por outbox; devuelve el servicio (se lee una vez).

        La tienda se entera de que le cancelaron: antes el cliente cancelaba y
        el dueno solo lo notaba mirando la agenda. Una sola lectura del
        servicio: la usan el aviso y la respuesta (B1-21).
        """
        svc_res = await self.db.execute(
            select(Service).where(Service.id == appointment.service_id)
        )
        service = svc_res.scalar_one_or_none()
        aviso: dict[str, JsonValue] = {
            "appointment_id": appointment.id,
            "client_name": client.full_name or "Un cliente",
            "service_name": services_label(
                getattr(service, "name", ""), appointment.extra_services_snapshot
            ),
            "starts_at": appointment.starts_at.isoformat(),
        }
        # El motivo que dejo el cliente viaja al aviso del duenio en una sola
        # linea: sin CR/LF no puede partir la notificacion ni el mail (B1-23).
        motivo = " ".join((reason or "").split())
        if motivo:
            aviso["reason"] = motivo
        self.db.add(
            OutboxMessage(
                store_id=appointment.store_id,
                event_type=NotificationType.APPOINTMENT_CANCELLED_BY_CLIENT.value,
                payload=aviso,
            )
        )
        return service

    async def _service_and_staff(self, original: Appointment) -> tuple[Service, Staff]:
        svc_res = await self.db.execute(
            select(Service).where(Service.id == original.service_id)
        )
        service = svc_res.scalar_one_or_none()
        if not service:
            raise ServiceNotFoundException(identifier=str(original.service_id))

        stf_res = await self.db.execute(
            select(Staff).where(Staff.id == original.staff_id)
        )
        staff = stf_res.scalar_one_or_none()
        if not staff:
            raise StaffNotFoundException(identifier=str(original.staff_id))
        return service, staff

    async def _check_new_slot(
        self,
        original: Appointment,
        staff: Staff,
        new_starts_at: datetime,
        new_ends_at: datetime,
    ) -> None:
        """El nuevo horario respeta las MISMAS reglas que una reserva nueva.

        Antelacion minima, agenda del profesional, bloqueos y choques. Horario,
        bloqueo y choque salen de la MISMA funcion que el alta publica (B1-19);
        el lock del profesional y la relectura bajo lock quedan en el
        repositorio (regla 4); el turno que se mueve no choca consigo mismo.
        """
        new_starts_utc = (
            new_starts_at
            if new_starts_at.tzinfo
            else new_starts_at.replace(tzinfo=timezone.utc)
        )
        store = await self.repo.get_store_by_id(original.store_id)
        notice_hours = getattr(store, "min_booking_notice_hours", 2) or 0
        if new_starts_utc < datetime.now(timezone.utc) + timedelta(hours=notice_hours):
            raise BookingNoticeException(notice_hours)
        rechazo = await self.repo.staff_can_take_range(
            staff.id,
            new_starts_at,
            new_ends_at,
            store_id=original.store_id,
            buffer_minutes=getattr(store, "buffer_minutes", 0) or 0,
            exclude_appointment_id=original.id,
        )
        if rechazo is RangeRejection.OUT_OF_SCHEDULE:
            raise AppException(
                message="El profesional no atiende en ese horario",
                http_status=status.HTTP_409_CONFLICT,
                error_code="OUT_OF_SCHEDULE",
            )
        if rechazo is RangeRejection.BLOCKED:
            raise AppException(
                message="Ese horario esta bloqueado en la agenda",
                http_status=status.HTTP_409_CONFLICT,
                error_code="SCHEDULE_BLOCKED",
            )
        if rechazo is RangeRejection.TAKEN:
            raise AppointmentConflictException()


def _selection_rule_snapshot(request: _BookingRequest) -> dict[str, JsonValue]:
    """Que servicio aporto la regla de la sena y el desglose de lineas, solo
    en un turno de varios servicios (decision de Mateo, 2026-10-16). Vacio en
    la reserva de siempre: su ``deposit_rule`` no cambia."""
    if not request.extra_services:
        return {}
    regla = request.deposit_rule_service
    lineas: list[JsonValue] = [
        {
            "public_id": request.service.public_id,
            "name": request.service.name,
            "price": str(request.base_price),
        }
    ]
    lineas += [
        {"public_id": line.public_id, "name": line.name, "price": str(line.price)}
        for line in request.extras.lines
    ]
    return {
        "extra_services_amount": str(request.extras.amount),
        "rule_service_id": regla.public_id if regla is not None else None,
        "lines": lineas,
    }


def _rescheduled_copy(
    original: Appointment,
    client: User,
    service: Service,
    data: ClientRescheduleRequest,
    new_ends_at: datetime,
    estado_previo: str,
    whatsapp_deposit: Payment | None = None,
) -> Appointment:
    # El turno movido conserva el estado del original (AUD2-B1-14): antes
    # nacia siempre con el default de la columna, asi que un turno confirmado
    # volvia a "pendiente de confirmar" sin que nadie se enterara y el job de
    # expiracion lo levantaba a la hora de inicio. ``client_reschedule_denial``
    # frena el cobro vivo de MP (link del panel, D1) y el pago acreditado, asi
    # que lo que se conserva es un ``confirmed`` sin cobro (sin ``expires_at``:
    # no hay retencion que vencer) o una sena por WhatsApp pendiente
    # (``whatsapp_deposit``): sigue ``pending_payment`` y su plazo se recalcula
    # contra el horario nuevo (``whatsapp_hold_deadline``), porque el plazo es
    # "hasta 2 h antes del turno".
    confirmado = estado_previo == AppointmentStatus.CONFIRMED.value
    if whatsapp_deposit is not None:
        estado = AppointmentStatus.PENDING_PAYMENT.value
        vence: datetime | None = whatsapp_hold_deadline(data.new_starts_at)
    elif confirmado:
        estado, vence = AppointmentStatus.CONFIRMED.value, None
    else:
        # Un ``pending`` sin cobro: desde el 2026-10-20 el alta publica sin
        # cobro nace confirmada (decision de Mateo), asi que aca solo llegan
        # los de antes, que se siguen moviendo con su criterio: retiene el
        # horario hasta que empieza y despues lo levanta el job de expiracion
        # si nadie lo confirmo (B1-22).
        estado, vence = AppointmentStatus.PENDING.value, data.new_starts_at
    return Appointment(
        store_id=original.store_id,
        staff_id=original.staff_id,
        service_id=original.service_id,
        client_id=original.client_id,
        starts_at=data.new_starts_at,
        ends_at=new_ends_at,
        duration_minutes=rescheduled_duration(service, original),
        # Preservar el precio congelado del turno original, con sus
        # adicionales y sus servicios extra (el total ya los incluye).
        price_amount=original.price_amount,
        addons_amount=original.addons_amount or Decimal("0.00"),
        addons_snapshot=original.addons_snapshot,
        extra_services_amount=original.extra_services_amount or Decimal("0.00"),
        extra_services_snapshot=original.extra_services_snapshot,
        client_name=client.full_name or client.email,
        client_email=client.email,
        client_phone=client.phone,
        notes=original.notes,
        # Del personal (#412): viaja con el turno y nunca sale por el portal.
        notes_staff=original.notes_staff,
        intake_answers=original.intake_answers or {},
        idempotency_key=data.idempotency_key,
        status=estado,
        expires_at=vence,
        # El turno movido sigue siendo del mismo origen (antiabuso, S5).
        booked_via=original.booked_via,
    )


def _pending_confirmation_message(
    appointment: Appointment,
    *,
    client_name: str,
    service_name: str,
    deposit: Payment | None,
) -> OutboxMessage:
    """Aviso al dueno de un turno que la tienda confirma a mano.

    Con una sena por WhatsApp pendiente (cobro ``manual``) lleva el canal, el
    importe y hasta cuando se retiene el turno: el aviso le dice al dueno que
    confirme desde Cobros y cuando se libera
    (``jobs._pending_confirmation_notification``). Lo publican el alta publica
    y la reprogramacion de una sena por WhatsApp, que cambia el plazo.
    """
    payload: dict[str, JsonValue] = {
        "appointment_id": appointment.id,
        "client_name": client_name,
        "service_name": service_name,
    }
    if deposit is not None and deposit.provider == PAYMENT_PROVIDER_MANUAL:
        expires_at = appointment.expires_at
        payload |= {
            "channel": "whatsapp",
            "amount": str(deposit.amount),
            "expires_at": ensure_utc_aware(expires_at).isoformat()
            if expires_at
            else None,
        }
    return OutboxMessage(
        store_id=appointment.store_id,
        event_type=NotificationType.APPOINTMENT_PENDING_CONFIRMATION.value,
        payload=payload,
    )


def _booked_online_message(
    appointment: Appointment, *, client_name: str, service_name: str
) -> OutboxMessage:
    """Aviso al dueno de una reserva publica sin cobro: ya nacio confirmada
    (decision de Mateo, 2026-10-20), asi que solo le cuenta quien, que y
    cuando (``jobs._booked_online_notification``)."""
    return OutboxMessage(
        store_id=appointment.store_id,
        event_type=NotificationType.APPOINTMENT_BOOKED_ONLINE.value,
        payload={
            "appointment_id": appointment.id,
            "client_name": client_name,
            "service_name": service_name,
            "starts_at": ensure_utc_aware(appointment.starts_at).isoformat(),
        },
    )


def _deposit_deadline(appointment: Appointment) -> datetime | None:
    """El plazo para pagar la sena (la retencion del turno), en UTC aware."""
    if appointment.status != AppointmentStatus.PENDING_PAYMENT.value:
        return None
    return ensure_utc_aware(appointment.expires_at) if appointment.expires_at else None


def _self_service_response(
    appointment: Appointment,
    service: Service | None,
    staff: Staff | None,
    client: User,
    phone: str,
) -> PublicBookingResponse:
    return PublicBookingResponse(
        public_id=appointment.public_id,
        service_id=service.public_id if service else str(appointment.service_id),
        service_name=service.name if service else "",
        staff_id=staff.public_id if staff else str(appointment.staff_id),
        staff_name=staff.display_name if staff else "",
        starts_at=appointment.starts_at,
        ends_at=appointment.ends_at,
        status=appointment.status,
        client_name=client.full_name or "Cliente",
        client_phone=phone,
        notes=appointment.notes,
        custom_fields=appointment.intake_answers or {},
        # Por autogestion solo una sena por WhatsApp queda pendiente (la de MP
        # no se mueve): el cliente ve su plazo nuevo.
        payment_required=_deposit_deadline(appointment) is not None,
        deposit_channel="whatsapp" if _deposit_deadline(appointment) else None,
        deposit_deadline=_deposit_deadline(appointment),
        addons=addon_lines(appointment.addons_snapshot),
        addons_amount=float(appointment.addons_amount or 0),
        extra_services=extra_service_items(appointment.extra_services_snapshot),
        services_label=services_label(
            service.name if service else "", appointment.extra_services_snapshot
        ),
        extra_services_amount=float(appointment.extra_services_amount or 0),
    )


def _replayed_booking_response(
    data: PublicBookingCreate,
    appointment: Appointment,
    service: Service,
    staff: Staff,
    payment: Payment | None,
    redemption: PromotionRedemption | None,
    *,
    custom_fields: dict[str, str],
) -> PublicBookingResponse:
    """``_booking_response`` desde la base, para la repeticion (#415).

    Nombre, telefono y nota son los del pedido, como la primera vez: los de la
    ficha pueden ser otros y quien reserva es anonimo. El link de pago sale
    solo mientras el turno espera esa sena: nunca manda a pagar de nuevo un
    cobro ya acreditado ni uno vencido.
    """
    awaiting = (
        payment
        if payment
        and payment.is_live_charge
        and appointment.status == AppointmentStatus.PENDING_PAYMENT.value
        else None
    )
    channel = channel_for(awaiting.provider) if awaiting else None
    total = appointment.price_amount or Decimal("0")
    discount = redemption.discount_amount if redemption else Decimal("0")
    addons_amount = appointment.addons_amount or Decimal("0")
    extras_amount = appointment.extra_services_amount or Decimal("0")
    return PublicBookingResponse(
        public_id=appointment.public_id,
        service_id=service.public_id,
        service_name=service.name,
        staff_id=staff.public_id,
        staff_name=staff.display_name,
        starts_at=appointment.starts_at,
        ends_at=appointment.ends_at,
        status=appointment.status,
        client_name=data.client_name,
        client_phone=data.client_phone,
        notes=data.notes,
        custom_fields=custom_fields,
        payment_required=awaiting is not None,
        deposit_channel=channel,
        deposit_deadline=_deposit_deadline(appointment),
        payment_status=payment.status if payment else None,
        payment_link=(
            awaiting.payment_link if awaiting and channel == "mercadopago" else None
        ),
        payment_public_id=payment.id if payment else None,
        payment_amount=float(payment.amount) if payment else 0.0,
        promotion_code=redemption.code_snapshot if redemption else None,
        # El precio congelado ya trae el descuento, los adicionales y los
        # extras: el del servicio principal sale despejando.
        service_price=float(total + discount - addons_amount - extras_amount),
        discount_amount=float(discount),
        final_price=float(total),
        addons=addon_lines(appointment.addons_snapshot),
        addons_amount=float(addons_amount),
        extra_services=extra_service_items(appointment.extra_services_snapshot),
        services_label=services_label(
            service.name, appointment.extra_services_snapshot
        ),
        extra_services_amount=float(extras_amount),
    )


def _booking_response(
    data: PublicBookingCreate, request: _BookingRequest, booking: _Booking
) -> PublicBookingResponse:
    appointment, payment = booking.appointment, booking.payment
    service, staff, quote = booking.service, booking.staff, booking.promotion_quote
    return PublicBookingResponse(
        public_id=appointment.public_id,
        service_id=service.public_id,
        service_name=service.name,
        staff_id=staff.public_id,
        staff_name=staff.display_name,
        starts_at=appointment.starts_at,
        ends_at=appointment.ends_at,
        status=appointment.status,
        client_name=data.client_name,
        client_phone=data.client_phone,
        notes=data.notes,
        custom_fields=appointment.intake_answers or request.custom_fields,
        payment_required=request.payment_required,
        # Canal explicito (revision 4R): el front no lo infiere de la falta
        # de link. El plazo es la retencion del turno: hasta ahi se paga.
        deposit_channel=request.deposit_channel,
        deposit_deadline=_deposit_deadline(appointment),
        payment_status=payment.status if payment else None,
        # Por WhatsApp el cobro tiene un link placeholder que no existe.
        payment_link=(
            payment.payment_link
            if payment and request.deposit_channel == "mercadopago"
            else None
        ),
        payment_public_id=payment.id if payment else None,
        # Sin pago online se informa la misma decision que se evaluo arriba
        # (el precio final ya trae la promo cuando la hubo).
        payment_amount=float(payment.amount if payment else request.deposit.amount),
        promotion_code=quote.code if quote else None,
        service_price=float(request.base_price),
        discount_amount=float(quote.discount_amount) if quote else 0.0,
        # Total: servicio + adicionales, con la promo si la hubo (el
        # descuento ya cuenta los adicionales).
        final_price=float(quote.final_amount if quote else request.gross_price),
        addons=addon_lines(appointment.addons_snapshot),
        addons_amount=float(request.addons.total),
        extra_services=extra_service_items(appointment.extra_services_snapshot),
        services_label=services_label(
            service.name, appointment.extra_services_snapshot
        ),
        extra_services_amount=float(request.extras.amount),
    )
