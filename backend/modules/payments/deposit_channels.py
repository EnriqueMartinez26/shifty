"""Por donde se cobra la sena de una reserva.

Decision de Mateo (2026-10-03): una sena OBLIGATORIA se paga por Mercado Pago
o por WhatsApp (transferencia o efectivo coordinados en el chat). Cuando el
cliente paga por WhatsApp, el personal de la tienda confirma el pago a mano
desde el panel (``PaymentService.manual_confirm``).

Una tienda que pide una sena obligatoria tiene que tener al menos un canal:

- ``mercadopago``: los cobros online prendidos (flag ``payments``) y una
  cuenta de Mercado Pago conectada (``payments.service.mercadopago_connected``,
  el mismo predicado que usa la preferencia);
- ``whatsapp``: un WhatsApp de la tienda que se pueda convertir en link de
  wa.me (``core.whatsapp_phone``, la misma regla que el boton del front).

Se exige al configurar la sena (``services.service.ServiceCatalogService``) y
otra vez al reservar (``resolve_deposit_channel``): la tienda puede borrar su
WhatsApp, apagar los cobros o desconectar MP despues, y un turno que nunca se
podria pagar no se crea (409 ``DEPOSIT_CHANNEL_UNAVAILABLE``). Cuando eso pasa
la tienda se entera dos veces: al perder el ultimo canal
(``warn_if_deposit_channel_lost``, aviso al panel y por mail) y cuando un
cliente rebota (``report_deposit_channel_unavailable``, log y Sentry).

Una sena por WhatsApp se representa igual que la de MP: turno
``pending_payment`` y un ``Payment`` ``pending`` con link placeholder. Lo
distingue ``Payment.provider = "manual"``: sin link ni consulta a MP, vence
directo por el grafo. Su retencion es otra (``whatsapp_hold_deadline``).

Reserva lejana (decision de Mateo, 2026-10-20): un turno que empieza a mas de
``FAR_BOOKING_DAYS`` dias de calendario argentino y pide una sena obligatoria
solo se cobra por Mercado Pago. Elegir WhatsApp es 422
``FAR_BOOKING_REQUIRES_MERCADOPAGO``; una tienda sin MP usable no toma esa
reserva (422 ``FAR_BOOKING_UNAVAILABLE``). Los dos se deciden antes de
escribir nada; un servicio sin sena obligatoria no cambia.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal

import structlog
from fastapi import status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.exceptions import AppException, StoreNotFoundException, ValidationException
from core.feature_flags import is_store_feature_enabled
from core.observability import OncePer, report_exception
from core.utils import ARGENTINA_TZ, ensure_utc_aware, now_utc, today_local
from core.whatsapp_phone import normalize_phone_for_whatsapp
from modules.notifications.model import NotificationType
from modules.payments.deposit_rules import (
    UNKNOWN_HISTORY,
    DepositRules,
    decide_selection_deposit,
    selection_deposit_mode,
)
from modules.payments.model import (
    PAYMENT_PROVIDER_MANUAL,
    PAYMENT_PROVIDER_MERCADOPAGO,
    OutboxMessage,
    PaymentGatewayConfig,
)
from modules.payments.service import (
    _get_store,
    gateway_has_usable_token,
    mercadopago_connected,
)
from modules.services.model import Service
from modules.stores.model import Store

logger = structlog.get_logger()

DepositChannel = Literal["mercadopago", "whatsapp"]

# ---------------------------------------------------------------------------
# Retencion de una sena por WhatsApp (decision de Mateo, 2026-10-03)
# ---------------------------------------------------------------------------
# La de MP es corta (``PAYMENT_HOLD_MINUTES``, 30): el cliente paga en el
# checkout al toque. Por WhatsApp hay una persona del otro lado que tiene que
# leer el chat y pasar los datos, y el cliente transferir: 30 minutos dejaba
# afuera a quien reservaba de noche (revision 4R de la PR #108). El turno se
# retiene hasta ``WHATSAPP_HOLD_LEAD`` antes de que empiece, para que si se
# libera alguien mas alcance a tomarlo.
WHATSAPP_HOLD_LEAD = timedelta(hours=2)
# Piso: si el turno empieza tan pronto que ``inicio - LEAD`` ya paso o cae en
# menos de esto, el cliente igual tiene esta ventana (la misma que MP) para
# pagar, nunca mas alla del inicio del turno.
WHATSAPP_MIN_HOLD = timedelta(minutes=30)


def whatsapp_hold_deadline(
    starts_at: datetime, *, now: datetime | None = None
) -> datetime:
    """Hasta cuando se retiene un turno con la sena por WhatsApp pendiente.

    ``inicio - WHATSAPP_HOLD_LEAD``; si eso cae antes de ``ahora +
    WHATSAPP_MIN_HOLD``, ``ahora + WHATSAPP_MIN_HOLD``; y nunca despues del
    inicio. Dos horas son un intervalo absoluto, no un dia de calendario: la
    resta en UTC es la correcta (regla 24). Devuelve un instante UTC aware;
    la hora argentina es presentacion (el mail, el aviso y la pantalla).
    """
    inicio = ensure_utc_aware(starts_at)
    ahora = ensure_utc_aware(now) if now is not None else now_utc()
    plazo = inicio - WHATSAPP_HOLD_LEAD
    piso = ahora + WHATSAPP_MIN_HOLD
    if plazo < piso:
        plazo = min(piso, inicio)
    return plazo


# ---------------------------------------------------------------------------
# Reserva lejana (decision de Mateo, 2026-10-20)
# ---------------------------------------------------------------------------
# Un turno a mas de esta cantidad de dias de calendario (hora argentina) con
# sena obligatoria se cobra solo por Mercado Pago: por WhatsApp la sena quedaba
# retenida semanas sin plata de por medio. Se cuenta por dia local, no por
# horas (regla 24): el dia de hoy + 30 todavia no es lejano, el + 31 si.
FAR_BOOKING_DAYS = 30


def is_far_day(day: date, *, today: date | None = None) -> bool:
    """El dia local ``day`` cae despues de hoy + ``FAR_BOOKING_DAYS``."""
    hoy = today if today is not None else today_local()
    return day > hoy + timedelta(days=FAR_BOOKING_DAYS)


def is_far_booking(starts_at: datetime, *, today: date | None = None) -> bool:
    """El turno empieza en un dia local lejano (``is_far_day``).

    Un naive es UTC (regla 24). Una fecha que no se puede llevar a hora local
    (anio 9999 con offset) cuenta como lejana: nunca levanta ``OverflowError``
    (500), y de todos modos la corta el tope de ``MAX_BOOKING_AHEAD``.
    """
    aware = starts_at if starts_at.tzinfo else starts_at.replace(tzinfo=timezone.utc)
    try:
        dia = aware.astimezone(ARGENTINA_TZ).date()
    except OverflowError:
        return True
    return is_far_day(dia, today=today)


class FarBookingRequiresMercadoPagoError(AppException):
    """422: el turno es lejano y su sena obligatoria se eligio por WhatsApp
    (o es una sena por WhatsApp que se quiere mover a una fecha lejana)."""

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            message=message
            or (
                f"Para reservar con más de {FAR_BOOKING_DAYS} días de "
                "anticipación, la seña se paga con Mercado Pago."
            ),
            http_status=status.HTTP_422_UNPROCESSABLE_CONTENT,
            error_code="FAR_BOOKING_REQUIRES_MERCADOPAGO",
        )


# La autogestion no cambia el canal de la sena: una por WhatsApp pendiente
# no se mueve a un dia lejano (``reschedule_by_client``).
FAR_WHATSAPP_RESCHEDULE_DENIED = (
    "Un turno con la seña pendiente por WhatsApp se puede mover hasta "
    f"{FAR_BOOKING_DAYS} días adelante. Elegí una fecha más cercana."
)


class FarBookingUnavailableError(AppException):
    """422: el turno es lejano, pide sena obligatoria y la tienda no tiene
    Mercado Pago usable. Mensaje neutro (regla 20): no dice que le falta a la
    tienda, solo hasta cuando se puede reservar."""

    def __init__(self) -> None:
        super().__init__(
            message=(
                f"Este servicio se puede reservar con hasta {FAR_BOOKING_DAYS} "
                "días de anticipación. Elegí una fecha más cercana."
            ),
            http_status=status.HTTP_422_UNPROCESSABLE_CONTENT,
            error_code="FAR_BOOKING_UNAVAILABLE",
        )


def far_booking_rule_applies(
    *, far_booking: bool, deposit_mode: str, deposit_amount: Decimal
) -> bool:
    """La regla de la reserva lejana alcanza a esta reserva: es lejana y su
    sena es obligatoria y mayor a cero. Sin sena (o con sena opcional) no."""
    return far_booking and deposit_mode == "required" and deposit_amount > 0


# ---------------------------------------------------------------------------
# Canales
# ---------------------------------------------------------------------------


def provider_for(channel: DepositChannel) -> str:
    """``Payment.provider`` del cobro de una sena que se paga por ``channel``."""
    if channel == "whatsapp":
        return PAYMENT_PROVIDER_MANUAL
    return PAYMENT_PROVIDER_MERCADOPAGO


def channel_for(provider: str | None) -> DepositChannel:
    """Canal por el que se paga la sena de un cobro: inversa de ``provider_for``."""
    return "whatsapp" if provider == PAYMENT_PROVIDER_MANUAL else "mercadopago"


def deposit_mode_of(service: object) -> str:
    """Modo de sena del servicio (``none`` si no tiene)."""
    return str(getattr(service, "deposit_mode", "none") or "none")


@dataclass(frozen=True)
class DepositChannels:
    """Canales con los que la tienda puede cobrar una sena hoy, y el flag de
    cobros online (``payments``), que tambien decide ``auto`` sin sena
    obligatoria."""

    mercadopago: bool
    whatsapp: bool
    payments_enabled: bool

    @property
    def any(self) -> bool:
        return self.mercadopago or self.whatsapp


class DepositChannelUnavailableError(AppException):
    """409 al reservar: la sena es obligatoria y la tienda no tiene con que
    cobrarla. Mensaje neutro (regla 20): no dice que le falta a la tienda."""

    def __init__(self) -> None:
        super().__init__(
            message=(
                "Este negocio no puede cobrar la seña de este servicio en este "
                "momento. Comunicate con el negocio para reservar."
            ),
            http_status=status.HTTP_409_CONFLICT,
            error_code="DEPOSIT_CHANNEL_UNAVAILABLE",
        )


class DepositChannelRequiredError(AppException):
    """422 al configurar una sena obligatoria sin canal (panel del dueno)."""

    def __init__(self) -> None:
        super().__init__(
            message=(
                "Para pedir una seña obligatoria, conectá Mercado Pago (con los "
                "cobros online activos) o cargá en Configuración un WhatsApp "
                "válido del negocio (con código de área). Sin uno de los dos, "
                "el cliente no tiene cómo pagarla."
            ),
            http_status=status.HTTP_422_UNPROCESSABLE_CONTENT,
            error_code="DEPOSIT_CHANNEL_REQUIRED",
        )


async def deposit_channels_of(db: AsyncSession, store: Store) -> DepositChannels:
    """Los canales de la tienda. Una consulta (la de MP) solo si el flag de
    cobros esta prendido."""
    payments_enabled = is_store_feature_enabled(store.feature_flags, "payments")
    mercadopago = payments_enabled and await mercadopago_connected(db, store.id)
    whatsapp = normalize_phone_for_whatsapp(store.whatsapp_number) is not None
    return DepositChannels(
        mercadopago=mercadopago,
        whatsapp=whatsapp,
        payments_enabled=payments_enabled,
    )


def deposit_channels_from(
    store: Store, gateway: PaymentGatewayConfig | None
) -> DepositChannels:
    """``deposit_channels_of`` con la config de MP ya leida (``None``: no hay):
    para quien la trae en la misma sentencia que la tienda y no quiere otra
    consulta. Mismo predicado (``gateway_has_usable_token``)."""
    payments_enabled = is_store_feature_enabled(store.feature_flags, "payments")
    return DepositChannels(
        mercadopago=payments_enabled and gateway_has_usable_token(gateway),
        whatsapp=normalize_phone_for_whatsapp(store.whatsapp_number) is not None,
        payments_enabled=payments_enabled,
    )


def far_limit_days(channels: DepositChannels) -> int | None:
    """Hasta cuantos dias adelante se reserva un servicio con sena obligatoria
    en esta tienda: ``FAR_BOOKING_DAYS`` sin MP usable, ``None`` (sin tope de
    esta regla) con MP. Para que el portal corte el calendario."""
    return None if channels.mercadopago else FAR_BOOKING_DAYS


async def deposit_channels_for(
    db: AsyncSession, store: Store, *, deposit_mode: str
) -> DepositChannels:
    """Los canales que importan para un servicio con este modo de sena.

    Atajo: los canales solo deciden una sena OBLIGATORIA, asi que para el
    resto no se consulta la config de MP (una lectura menos en cada reserva y
    en cada preview); se informan sin canales y con el flag, que es lo unico
    que ``resolve_deposit_channel`` mira en ese caso.
    """
    if deposit_mode == "required":
        return await deposit_channels_of(db, store)
    return DepositChannels(
        mercadopago=False,
        whatsapp=False,
        payments_enabled=is_store_feature_enabled(store.feature_flags, "payments"),
    )


async def require_deposit_channel(db: AsyncSession, store_id: str) -> None:
    """Configurar una sena obligatoria exige un canal (422 si no hay)."""
    store = await _get_store(db, store_id)
    if store is None:
        raise StoreNotFoundException()
    if not (await deposit_channels_of(db, store)).any:
        raise DepositChannelRequiredError()


def _whatsapp_usable(
    channels: DepositChannels, allow_manual_coordination: bool
) -> bool:
    """WhatsApp cobra la sena si la tienda lo tiene y, cuando tambien hay MP,
    acepta coordinar por fuera. ``allow_manual_coordination`` en falso solo
    obliga a pagar online cuando se puede: sin MP no deja a nadie sin canal
    (mismo criterio que tenia ``online_payment_mandatory``)."""
    return channels.whatsapp and (allow_manual_coordination or not channels.mercadopago)


def online_payment_mandatory(
    *,
    channels: DepositChannels,
    deposit_amount: Decimal,
    deposit_mode: str,
    allow_manual_coordination: bool,
    far_booking: bool = False,
) -> bool:
    """La sena obligatoria solo se puede pagar por Mercado Pago: sin WhatsApp
    usable, o porque la reserva es lejana (decision de Mateo, 2026-10-20)."""
    if not (deposit_mode == "required" and deposit_amount > 0 and channels.mercadopago):
        return False
    return far_booking or not _whatsapp_usable(channels, allow_manual_coordination)


def booking_blocked_code(
    *,
    channels: DepositChannels,
    deposit_amount: Decimal,
    deposit_mode: str,
    allow_manual_coordination: bool,
    far_booking: bool = False,
) -> str | None:
    """El codigo con el que el alta rechazaria esta reserva por su canal de
    cobro, pague como pague el cliente, o ``None`` si se puede reservar.

    Para el preview de la sena: el cliente ve la regla antes de reservar. Es
    ``resolve_deposit_channel`` con ``auto`` (el metodo que mas canales
    acepta), asi que no puede divergir del alta.
    """
    try:
        resolve_deposit_channel(
            "auto",
            channels=channels,
            deposit_amount=deposit_amount,
            deposit_mode=deposit_mode,
            allow_manual_coordination=allow_manual_coordination,
            far_booking=far_booking,
        )
    except (DepositChannelUnavailableError, FarBookingUnavailableError) as exc:
        return exc.error_code
    return None


def _explicit_mercadopago(*, payments_enabled: bool, deposit_amount: Decimal) -> None:
    if deposit_amount <= 0:
        raise ValidationException(
            "Este servicio no tiene una seña configurada para Mercado Pago"
        )
    if not payments_enabled:
        raise ValidationException(
            "La tienda no tiene habilitados los cobros con Mercado Pago"
        )


def _required_deposit_channel(
    payment_method: str, channels: DepositChannels, allow_manual_coordination: bool
) -> DepositChannel:
    whatsapp = _whatsapp_usable(channels, allow_manual_coordination)
    if payment_method == "manual":
        if whatsapp:
            return "whatsapp"
        if channels.mercadopago:
            raise ValidationException(
                "Este servicio requiere pagar la seña con Mercado Pago para reservar"
            )
        raise DepositChannelUnavailableError()
    if channels.mercadopago:
        return "mercadopago"
    if whatsapp:
        return "whatsapp"
    raise DepositChannelUnavailableError()


def resolve_deposit_channel(
    payment_method: str,
    *,
    channels: DepositChannels,
    deposit_amount: Decimal,
    deposit_mode: str,
    allow_manual_coordination: bool,
    far_booking: bool = False,
) -> DepositChannel | None:
    """Por donde se cobra la sena de esta reserva, o ``None`` si no se cobra.

    - ``mercadopago`` pedido explicito: igual que siempre (la seña y el flag;
      la cuenta sin conectar es el 409 ``PAYMENT_GATEWAY_NOT_CONNECTED`` al
      pedir el link).
    - Sin sena obligatoria (``optional``, ``none`` o importe 0): lo de
      siempre; ``auto`` cobra por MP si los cobros estan prendidos.
    - Sena obligatoria: ``auto`` prefiere MP y si no WhatsApp; ``manual`` es
      WhatsApp. Sin canal, 409 ``DEPOSIT_CHANNEL_UNAVAILABLE``.
    - Sena obligatoria en una reserva lejana (``far_booking``, decision de
      Mateo 2026-10-20): solo MP. Sin MP usable, 422
      ``FAR_BOOKING_UNAVAILABLE`` (pague como pague); con MP, ``manual`` es
      422 ``FAR_BOOKING_REQUIRES_MERCADOPAGO`` y ``auto`` es MP.

    Puede levantar ``ValidationException`` si el metodo pedido no es viable.
    """
    lejana = far_booking_rule_applies(
        far_booking=far_booking,
        deposit_mode=deposit_mode,
        deposit_amount=deposit_amount,
    )
    if lejana and not channels.mercadopago:
        raise FarBookingUnavailableError()
    if payment_method == "mercadopago":
        _explicit_mercadopago(
            payments_enabled=channels.payments_enabled, deposit_amount=deposit_amount
        )
        return "mercadopago"
    if deposit_amount <= 0:
        return None
    if deposit_mode != "required":
        auto_online = payment_method == "auto" and channels.payments_enabled
        return "mercadopago" if auto_online else None
    if lejana:
        if payment_method == "manual":
            raise FarBookingRequiresMercadoPagoError()
        return "mercadopago"
    return _required_deposit_channel(
        payment_method, channels, allow_manual_coordination
    )


def far_booking_blocked(
    services: Sequence[Service],
    store: Store,
    channels: DepositChannels,
    *,
    starts_at: datetime,
    now: datetime | None = None,
) -> bool:
    """Un turno de estos servicios que empiece en ``starts_at`` lo rechazaria
    el alta con 422 ``FAR_BOOKING_UNAVAILABLE`` (decision de Mateo,
    2026-10-20).

    Para quien todavia no tiene la reserva entera (la grilla publica, la lista
    de espera): la sena se estima con el precio de lista y sin historial (un
    recargo solo la sube; una promo que la deje en cero no se conoce) y la
    decision es la de ``resolve_deposit_channel`` (``booking_blocked_code``),
    la misma funcion del alta. Pura: los canales ya vienen resueltos.
    """
    if not services or selection_deposit_mode(services) != "required":
        return False
    if not is_far_booking(starts_at):
        return False
    ahora = now or now_utc()
    precio = sum((Decimal(str(s.price or 0)) for s in services), Decimal("0"))
    sena = decide_selection_deposit(
        services,
        price=precio,
        notice=ensure_utc_aware(starts_at) - ahora,
        rules=DepositRules.from_store(store),
        history=UNKNOWN_HISTORY,
    )
    return (
        booking_blocked_code(
            channels=channels,
            deposit_amount=sena.decision.amount,
            deposit_mode=selection_deposit_mode(services),
            allow_manual_coordination=store.allow_manual_coordination,
            far_booking=True,
        )
        == "FAR_BOOKING_UNAVAILABLE"
    )


# ---------------------------------------------------------------------------
# Observabilidad: la tienda se quedo sin canal (revision 4R de la PR #108, W2)
# ---------------------------------------------------------------------------

# Un cliente que rebota con 409 ``DEPOSIT_CHANNEL_UNAVAILABLE`` deja un
# warning con ids y un evento a Sentry, a lo sumo uno por tienda cada
# ``_ALERT_EVERY_SECONDS`` y proceso: una rafaga de reintentos no inunda el log
# y el 409, que el dueno no ve, no queda en silencio. La misma ventana para los
# dos (re-revision de la PR #108: el "una vez por tienda" de Sentry era un set
# que solo crecia y avisaba una sola vez en la vida del proceso).
_ALERT_EVERY_SECONDS = 3600.0
_alertas = OncePer(_ALERT_EVERY_SECONDS)


class DepositChannelUnavailableAlert(RuntimeError):
    """Para Sentry: una tienda pide sena obligatoria y no tiene con que
    cobrarla (``report_deposit_channel_unavailable``)."""


def report_deposit_channel_unavailable(
    *, store_id: str, service_id: str, clock: float | None = None
) -> None:
    """Deja rastro de una reserva rechazada por falta de canal de cobro."""
    if not _alertas.allow(store_id, now=clock):
        return
    logger.warning(
        "deposit_channel_unavailable", store_id=store_id, service_id=service_id
    )
    report_exception(
        DepositChannelUnavailableAlert("sena obligatoria sin canal de cobro"),
        store_id=store_id,
        service_id=service_id,
    )


# El rebote por la reserva lejana (``FAR_BOOKING_UNAVAILABLE``) deja el mismo
# rastro, con su propia ventana: la tienda no tiene MP y un cliente quiso un
# servicio con sena a mas de 30 dias (revision de la PR #236).
_alertas_lejanas = OncePer(_ALERT_EVERY_SECONDS)


class FarBookingUnavailableAlert(RuntimeError):
    """Para Sentry: un cliente quiso reservar lejos un servicio con sena
    obligatoria en una tienda sin MP usable (``report_far_booking_unavailable``)."""


def report_far_booking_unavailable(
    *, store_id: str, service_id: str, clock: float | None = None
) -> None:
    """Rastro de una reserva o un alta en la lista de espera rechazada con 422
    ``FAR_BOOKING_UNAVAILABLE``: warning con ids y Sentry, a lo sumo uno por
    tienda y hora."""
    if not _alertas_lejanas.allow(store_id, now=clock):
        return
    logger.warning("far_booking_unavailable", store_id=store_id, service_id=service_id)
    report_exception(
        FarBookingUnavailableAlert("reserva lejana con sena sin Mercado Pago"),
        store_id=store_id,
        service_id=service_id,
    )


async def _has_required_deposit_services(db: AsyncSession, store_id: str) -> bool:
    found = await db.scalar(
        select(Service.id)
        .where(
            Service.store_id == store_id,
            Service.is_active.is_(True),
            Service.deposit_mode == "required",
        )
        .limit(1)
    )
    return found is not None


async def warn_if_deposit_channel_lost(
    db: AsyncSession, store: Store, before: DepositChannels
) -> bool:
    """Avisa al dueno si este cambio le saco el ULTIMO canal de cobro.

    Lo llaman los tres caminos que pueden sacarlo, con ``before`` leido antes
    del cambio y la sesion ya con el cambio aplicado (sin commit): editar la
    tienda (el WhatsApp), apagar los cobros online y desconectar MP. Si tenia
    canal, ya no tiene y le quedan servicios activos con sena obligatoria,
    publica ``store.deposit_channel_lost`` al outbox en la misma transaccion:
    el lote lo vuelve aviso del panel y mail a los admins despues del commit.

    Un aviso y no un bloqueo (eleccion tecnica del coordinador): sacar el
    WhatsApp o desconectar MP puede ser justo lo que la tienda necesita (un
    numero que cambio, una cuenta comprometida), y frenarlo la dejaria con un
    canal que no quiere. Lo que queda frenado es la reserva (409), y el aviso
    le dice como arreglarlo. Devuelve si aviso.
    """
    if not before.any:
        return False
    if (await deposit_channels_of(db, store)).any:
        return False
    if not await _has_required_deposit_services(db, store.id):
        return False
    logger.warning("deposit_channel_lost", store_id=store.id)
    db.add(
        OutboxMessage(
            store_id=store.id,
            event_type=NotificationType.DEPOSIT_CHANNEL_LOST.value,
            payload={"store_id": store.id},
        )
    )
    return True
