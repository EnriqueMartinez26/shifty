"""
Router Público del Turnero.

Rutas sin autenticación para reservas, OTP y autogestión del cliente.
"""

import hashlib
import html
import ipaddress
import re
import unicodedata
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Annotated
from urllib.parse import quote, urlsplit, urlunsplit

import structlog
from pydantic import StringConstraints
from fastapi import (
    BackgroundTasks,
    Depends,
    Header,
    Path,
    Query,
    Request,
    Response,
    status,
)
from fastapi.responses import HTMLResponse
from core.router import CanonicalAPIRouter
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from core.database import get_db, tenant_bypass
from core.feature_flags import SUGGESTED_SLOTS_ONLY_FLAG
from core.exceptions import (
    AppException,
    AppointmentNotFoundException,
    ServiceNotFoundException,
    StoreNotFoundException,
    ValidationException,
)
from core.idempotency import (
    OperationReference,
    idempotency_guard,
    idempotency_release,
    idempotency_save,
    read_reference,
    request_fingerprint,
)
from core.rate_limit import client_ip_from_request, enforce_rate_limit
from core.redis import get_availability_cache, get_redis
from core.validation import PUBLIC_ID_PATTERN
from modules.appointments.availability import AvailabilityService, StoreRules
from modules.appointments.model import Appointment
from modules.billing.service import store_is_suspended
from modules.notifications.tasks import enqueue_otp_email
from modules.otp.client_token import CLIENT_TOKEN_HEADER
from modules.otp.service import OtpService
from modules.payments.deposit_channels import (
    booking_blocked_code,
    deposit_channels_for,
    deposit_channels_from,
    far_limit_days,
    is_far_booking,
    online_payment_mandatory,
)
from modules.payments.deposit_rules import (
    UNKNOWN_HISTORY,
    ClientHistory,
    selection_deposit_mode,
)
from modules.payments.model import Payment
from modules.payments.on_demand import (
    request_on_demand_reconciliation,
    wants_on_demand_reconciliation,
)
from modules.promotions.service import quote_promotion
from modules.public_api.repository import PublicRepository
from modules.public_api.service import (
    PublicBookingService,
    client_cancel_denial,
    require_public_availability_day,
    client_may_leave,
    client_reschedule_denial,
    decide_selection,
    extra_service_items,
    far_day_closed_by_deposit,
    gross_total,
    quote_addons,
    resolve_extra_services,
    require_recent_client_otp as _require_recent_client_otp,
)
from modules.public_api.schemas import (
    ClientAppointmentItem,
    ClientAppointmentsResponse,
    ClientCancelRequest,
    ClientRescheduleRequest,
    OtpRequestPayload,
    OtpVerifyPayload,
    PublicBookingCreate,
    PublicBookingResponse,
    PublicDepositPreviewResponse,
    PublicPromotionPreviewResponse,
    PublicPaymentStatusResponse,
    PublicServiceResponse,
    PublicStaffResponse,
    PublicStoreRefResponse,
    PublicStoreResponse,
)
from modules.services.addons import AddonChoice, AddonsQuote
from modules.services.model import ADDONS_PER_SERVICE, Service
from modules.services.selection import (
    EXTRA_SERVICES_INPUT_MAX,
    ExtraServices,
    price_extra_services,
    services_label,
)
from modules.services.selection_errors import (
    MULTI_SERVICE_FLAG,
    require_selection_size,
)
from modules.services.schemas import ServiceAddonResponse
from modules.stores.media import absolute_media_url
from modules.stores.model import Store
from modules.stores.schemas import StoreCustomField

router = CanonicalAPIRouter(prefix="/public", tags=["Public Booking"])
logger = structlog.get_logger()
PublicIdPath = Annotated[
    str, Path(min_length=1, max_length=64, pattern=PUBLIC_ID_PATTERN)
]
PublicIdQuery = Annotated[
    str, Query(min_length=1, max_length=64, pattern=PUBLIC_ID_PATTERN)
]
# Un adicional elegido en el preview: ``<id publico>:<cantidad>``.
AddonQuery = Annotated[
    list[
        Annotated[
            str,
            StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}:\d{1,2}$"),
        ]
    ],
    Query(max_length=ADDONS_PER_SERVICE),
]
# Servicios extra del mismo turno (decision de Mateo, 2026-10-16):
# ``extra_service_id`` repetible, con el tope duro de la entrada (regla 9); el
# de producto (3 servicios en total) sale con 422 ``TOO_MANY_SERVICES``.
ExtraServiceQuery = Annotated[
    list[
        Annotated[
            str,
            StringConstraints(min_length=1, max_length=64, pattern=PUBLIC_ID_PATTERN),
        ]
    ],
    Query(max_length=EXTRA_SERVICES_INPUT_MAX),
]
# Los flags que la vitrina publica expone (``GET /public/stores/{slug}``).
PUBLIC_FEATURE_FLAGS = (
    "payments",
    "otp_booking",
    MULTI_SERVICE_FLAG,
    SUGGESTED_SLOTS_ONLY_FLAG,
)
# Token que ``/public/otp/verify`` le devuelve a quien verifico: la
# autogestion lo exige ademas de la verificacion en la base (2026-10-14,
# ``modules/otp/client_token.py``). Opcional en el esquema: faltante o
# invalido da el mismo 403 neutro ``OTP_VERIFICATION_REQUIRED``.
ClientTokenHeader = Annotated[str | None, Header(alias=CLIENT_TOKEN_HEADER)]

# El slug canonico es minuscula, pero la URL publica la tipean humanos:
# "MiBarberia" tiene que resolver a "mibarberia", no dar 422.
SlugPath = Annotated[
    str, Path(min_length=2, max_length=100, pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,98}$")
]

SHARE_FALLBACK_IMAGE = "https://shifty-ar.tech/og-shifty.jpg"
SHARE_METADATA_CACHE_CONTROL = "no-store"


def _safe_share_text(value: str | None, *, limit: int) -> str:
    """Normaliza texto de tienda antes de incrustarlo en etiquetas HTML."""
    if not value:
        return ""
    visible = "".join(
        char for char in value if unicodedata.category(char) not in {"Cc", "Cf", "Cs"}
    )
    return re.sub(r"\s+", " ", visible).strip()[:limit]


def _share_canonical_url(slug: str) -> str:
    """Construye una URL canónica desde config, nunca desde Host del request."""
    configured = urlsplit(settings.FRONTEND_URL)
    if (
        configured.scheme not in {"http", "https"}
        or not configured.hostname
        or configured.username is not None
        or configured.password is not None
    ):
        raise ValueError("FRONTEND_URL debe ser una URL HTTP(S) valida")
    try:
        configured.port
    except ValueError as exc:
        raise ValueError("FRONTEND_URL contiene un puerto invalido") from exc
    origin = urlunsplit((configured.scheme, configured.netloc, "", "", ""))
    return f"{origin}/b/{quote(slug, safe='')}"


def _share_image_url(value: str | None) -> str:
    """Resuelve medios internos sin solicitudes salientes y solo publica HTTPS."""
    if (
        not value
        or len(value) > 2048
        or any(
            char.isspace() or unicodedata.category(char).startswith("C")
            for char in value
        )
    ):
        return SHARE_FALLBACK_IMAGE
    candidate = absolute_media_url(value, settings.PUBLIC_API_URL)
    if not candidate or len(candidate) > 2048:
        return SHARE_FALLBACK_IMAGE
    try:
        parsed = urlsplit(candidate)
        # Acceder a port también valida el formato, aunque no se use el valor.
        parsed.port
    except ValueError:
        return SHARE_FALLBACK_IMAGE
    hostname = (parsed.hostname or "").rstrip(".").lower()
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        address = None
    if (
        parsed.scheme.lower() != "https"
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or any(char.isspace() for char in parsed.netloc)
        or hostname == "localhost"
        or hostname.endswith((".localhost", ".local", ".internal"))
        or (address is not None and not address.is_global)
    ):
        return SHARE_FALLBACK_IMAGE
    return urlunsplit(("https", parsed.netloc, parsed.path, parsed.query, ""))


def _share_metadata_fragment(
    *, name: str, description: str | None, slug: str, cover_url: str | None
) -> str:
    safe_name = _safe_share_text(name, limit=160) or "Shifty"
    title = _safe_share_text(f"{safe_name} | Shifty", limit=180)
    safe_description = _safe_share_text(description, limit=300)
    if not safe_description:
        safe_description = _safe_share_text(
            f"Reservá turnos online en {safe_name}.", limit=300
        )
    canonical = _share_canonical_url(slug)
    image = _share_image_url(cover_url)

    tags = (
        ("property", "og:title", title),
        ("property", "og:description", safe_description),
        ("property", "og:type", "website"),
        ("property", "og:url", canonical),
        ("property", "og:image", image),
        ("property", "og:site_name", "Shifty"),
        ("name", "twitter:card", "summary_large_image"),
        ("name", "twitter:title", title),
        ("name", "twitter:description", safe_description),
        ("name", "twitter:image", image),
    )
    return "\n".join(
        (
            f"<title>{html.escape(title, quote=True)}</title>",
            *(
                f'<meta {attribute}="{html.escape(key, quote=True)}" content="{html.escape(value, quote=True)}">'
                for attribute, key, value in tags
            ),
        )
    )


def _public_booking_idempotency_key(data: PublicBookingCreate) -> str:
    partes = [
        data.service_id,
        data.staff_id or "any",
        data.starts_at.isoformat(),
        data.client_phone,
    ]
    # Con servicios extra (2026-10-16) la seleccion es otra reserva: van
    # ordenados y SOLO si hay, asi la clave de un servicio solo no cambia.
    if data.extra_service_ids:
        partes.append("+".join(sorted(data.extra_service_ids)))
    raw_key = "|".join(partes)
    return "public-" + hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def _namespaced_cache_key(*parts: str) -> str:
    """Clave de Redis de un endpoint publico, SIEMPRE namespaceada (AUD2-B1-06).

    La cadena que manda el cliente es texto libre y se usaba tal cual como
    clave global (``idempotency:{key}``): quien mandara la misma recibia de
    vuelta la respuesta ajena (nombre, telefono, notas, link de pago y
    ``public_id`` del turno). Y la clave derivada del alta es sha256 de datos
    que un tercero puede conocer. Poniendo adelante a quien pertenece la
    operacion, la clave sigue siendo estable para el reintento del MISMO
    cliente y deja de ser un identificador global adivinable. El turno guarda
    la clave original: el unico de ``appointments.idempotency_key`` es la
    ultima defensa y no cambia.
    """
    return "public-" + hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def _booking_cache_key(data: PublicBookingCreate, idempotency_key: str) -> str:
    """Clave del alta publica: tienda, servicio y telefono del solicitante."""
    return _namespaced_cache_key(
        data.store_public_id or "",
        data.service_id,
        data.client_phone,
        idempotency_key,
    )


def _reschedule_cache_key(public_id: str, data: ClientRescheduleRequest) -> str:
    """Clave de la reprogramacion: el turno y el telefono que lo reclama."""
    return _namespaced_cache_key(public_id, data.phone, data.idempotency_key)


def _booking_fingerprint(data: PublicBookingCreate) -> str:
    """El pedido entero, sin la clave ni la trampa para bots: el tiempo de
    llenado cambia en cada reintento."""
    return request_fingerprint(
        "public-booking",
        data.model_dump(
            mode="json", exclude={"idempotency_key", "website", "form_elapsed_ms"}
        ),
    )


def _reschedule_fingerprint(public_id: str, data: ClientRescheduleRequest) -> str:
    return request_fingerprint(
        "public-reschedule",
        {
            "appointment": public_id,
            **data.model_dump(mode="json", exclude={"idempotency_key"}),
        },
    )


async def _save_reference(
    cache_key: str, response: PublicBookingResponse, request: str, redis: Redis
) -> None:
    """Deja la operacion repetible sin guardar datos del cliente (#415)."""
    reference = OperationReference(public_id=response.public_id, request=request)
    await idempotency_save(cache_key, reference.to_cache(), redis)


@router.get("/stores/{slug}", response_model=PublicStoreResponse)
async def get_store_by_slug(
    slug: SlugPath, db: AsyncSession = Depends(get_db)
) -> PublicStoreResponse:
    async with tenant_bypass(db):
        repo = PublicRepository(db)
        encontrada = await repo.get_store_by_slug(slug.lower())
        if encontrada is None:
            raise StoreNotFoundException(identifier=slug)
        store, gateway = encontrada
        # Tienda con la suscripcion suspendida: la vitrina publica desaparece
        # (mismo 404 que una tienda inexistente, sin revelar el motivo).
        if await store_is_suspended(db, store.id):
            raise StoreNotFoundException(identifier=slug)
        return PublicStoreResponse(
            public_id=store.public_id,
            name=store.name,
            slug=store.slug,
            business_type=store.business_type,
            logo_url=store.logo_url,
            primary_color=store.primary_color,
            cancellation_hours=store.cancellation_hours,
            description=store.description,
            cover_url=store.cover_url,
            cover_position=store.cover_position,
            whatsapp_number=store.whatsapp_number,
            website_url=store.website_url,
            allow_manual_coordination=store.allow_manual_coordination,
            deposit_policy=store.deposit_policy,
            custom_client_fields=[
                StoreCustomField.model_validate(field)
                for field in (store.custom_client_fields or [])
            ],
            # Solo los flags que la vitrina publica necesita (pago online, si
            # exige OTP y si se eligen varios servicios en un turno). No
            # exponer a anonimos capacidades internas de la tienda (ledger,
            # reportes avanzados, calendario nuevo).
            feature_flags={
                flag: bool(store.normalized_feature_flags.get(flag, False))
                for flag in PUBLIC_FEATURE_FLAGS
            },
            # Reserva lejana (decision de Mateo, 2026-10-20): sin MP usable, un
            # servicio con sena obligatoria se reserva hasta hoy + 30 dias
            # locales. Sale de la config ya leida con la tienda.
            deposit_far_limit_days=far_limit_days(
                deposit_channels_from(store, gateway)
            ),
        )


@router.get(
    "/share-metadata/{slug}",
    response_class=HTMLResponse,
    include_in_schema=False,
)
async def get_store_share_metadata(
    slug: SlugPath, response: Response, db: AsyncSession = Depends(get_db)
) -> HTMLResponse:
    """Fragmento privado de implementacion para el shell SSI del frontend.

    Solo devuelve datos de una tienda que ya puede verse en el portal publico.
    Los errores usan el mismo 404 neutro que la ficha publica de la tienda.
    """
    response.headers["Cache-Control"] = SHARE_METADATA_CACHE_CONTROL
    async with tenant_bypass(db):
        metadata = await PublicRepository(db).get_store_share_metadata_by_slug(
            slug.lower()
        )
        if metadata is None or await store_is_suspended(db, metadata.id):
            raise StoreNotFoundException(identifier=slug)

    fragment = _share_metadata_fragment(
        name=metadata.name,
        description=metadata.description,
        slug=metadata.slug,
        cover_url=metadata.cover_url,
    )
    return HTMLResponse(
        content=fragment,
        headers={"Cache-Control": SHARE_METADATA_CACHE_CONTROL},
    )


@router.get("/stores/{slug}/ref", response_model=PublicStoreRefResponse)
async def get_store_ref_by_slug(
    slug: SlugPath, response: Response, db: AsyncSession = Depends(get_db)
) -> PublicStoreRefResponse:
    """Slug -> tienda para "Mis turnos", tambien con la tienda suspendida (FF-16).

    La vitrina (``/stores/{slug}``) desaparece con la suscripcion suspendida
    y el cliente no podia llegar a cancelar ni reprogramar, que siguen
    permitidos (B1-06). Esto solo resuelve la referencia: inexistente o dada
    de baja es el mismo 404 neutro que la vitrina. Rate limit ``public-read``
    (middleware, GET bajo ``/public/``) y ``no-store``: el booleano cambia
    cuando la tienda regulariza.
    """
    response.headers["Cache-Control"] = "no-store"
    async with tenant_bypass(db):
        ref = await PublicRepository(db).get_store_ref_by_slug(slug.lower())
        if ref is None:
            raise StoreNotFoundException(identifier=slug)
        store_id, store_public_id, name = ref
        return PublicStoreRefResponse(
            store_public_id=store_public_id,
            name=name,
            accepts_new_bookings=not await store_is_suspended(db, store_id),
        )


# F1-29 (decision 11): servicios y profesionales se cachean en el edge
# (nginx proxy_cache) hasta 30 s, y 30 s mas mientras se renuevan; el
# navegador revalida siempre. Solo el 200: un error sale con el no-store del
# middleware. La vitrina, la disponibilidad, los previews, el OTP y la
# autogestion quedan no-store (suspension, politica de sena, flags).
PUBLIC_CATALOG_CACHE_CONTROL = (
    "public, max-age=0, s-maxage=30, stale-while-revalidate=30"
)


@router.get("/services", response_model=list[PublicServiceResponse])
async def get_public_services(
    store_public_id: PublicIdQuery,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> list[PublicServiceResponse]:
    response.headers["Cache-Control"] = PUBLIC_CATALOG_CACHE_CONTROL
    async with tenant_bypass(db):
        repo = PublicRepository(db)
        store = await repo.get_store_by_public_id(store_public_id)
        if not store:
            raise StoreNotFoundException(identifier=store_public_id)
        # Servicios y adicionales en UNA sentencia (presupuesto del endpoint).
        catalogo = await repo.get_services_with_addons(store.id)
        return [
            PublicServiceResponse(
                public_id=service.public_id,
                name=service.name,
                description=service.description,
                duration_minutes=service.duration_minutes,
                price=float(service.price),
                deposit_mode=getattr(service, "deposit_mode", "none") or "none",
                deposit_type=getattr(service, "deposit_type", "percent") or "percent",
                deposit_amount=float(service.deposit_amount)
                if service.deposit_amount is not None
                else None,
                color=service.color,
                image_url=service.image_url,
                requires_prior_design=service.requires_prior_design,
                prior_design_message=service.prior_design_message,
                addons=[ServiceAddonResponse.model_validate(a) for a in addons],
            )
            for service, addons in catalogo
        ]


@router.get("/staff", response_model=list[PublicStaffResponse])
async def get_public_staff(
    store_public_id: Annotated[
        str | None, Query(max_length=64, pattern=PUBLIC_ID_PATTERN)
    ] = None,
    service_id: Annotated[
        str | None, Query(max_length=64, pattern=PUBLIC_ID_PATTERN)
    ] = None,
    *,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> list[PublicStaffResponse]:
    response.headers["Cache-Control"] = PUBLIC_CATALOG_CACHE_CONTROL
    async with tenant_bypass(db):
        repo = PublicRepository(db)
        store_id = None
        if store_public_id:
            store = await repo.get_store_by_public_id(store_public_id)
            if not store:
                raise StoreNotFoundException(identifier=store_public_id)
            store_id = store.id

        if service_id:
            service = await repo.get_service_by_public_id(service_id)
            if not service:
                raise ServiceNotFoundException(identifier=service_id)
            if store_id is not None and service.store_id != store_id:
                raise ServiceNotFoundException(identifier=service_id)
            store_id = service.store_id

        if store_id is None:
            raise ValidationException("Debe indicar store_public_id o service_id")

        staff_members = await repo.get_staff(store_id, service_public_id=service_id)
        return [
            PublicStaffResponse(
                public_id=member.public_id,
                kind=getattr(member, "kind", None) or "person",
                first_name=member.first_name or "",
                last_name=member.last_name or "",
                email=None,
                display_name=member.display_name,
                service_ids=member.service_ids
                or [svc.public_id for svc in member.services],
            )
            for member in staff_members
        ]


def _public_availability_date(raw: str) -> date:
    try:
        search_date = date.fromisoformat(raw)
    except ValueError:
        raise ValidationException("Fecha inválida")
    return require_public_availability_day(search_date)


@router.get("/availability")
async def get_public_availability(
    store_public_id: PublicIdQuery,
    service_id: PublicIdQuery,
    date: Annotated[str, Query(pattern=r"^\d{4}-\d{2}-\d{2}$")],
    force_all: Annotated[bool, Query()] = False,
    extra_service_id: ExtraServiceQuery = [],
    db: AsyncSession = Depends(get_db),
    availability_cache: Redis = Depends(get_availability_cache),
) -> list[object]:
    """Slots del dia ``date`` (dia local argentino, ``YYYY-MM-DD``).

    Contrato: ``date`` tiene que caer entre ayer y hoy + 120 dias (hoy local,
    ``core.utils.today_local``); fuera de ese horizonte responde 422
    ``VALIDATION_ERROR`` sin tocar la base ni el cache (F1-11, decision 14
    del dueno, 2026-09-24: cada fecha es una clave de cache y la fecha libre
    dejaba su cardinalidad sin tope).

    ``extra_service_id`` (repetible, 2026-10-16): los demas servicios del
    turno. Con mas de 3 servicios, 422 ``TOO_MANY_SERVICES``; con mas de 480
    minutos, 422 ``SERVICES_TOO_LONG``. No mira el flag de la tienda: es de
    lectura, y apagarlo no deja sin grilla la reprogramacion de un turno de
    varios servicios ya tomado.

    ``force_all`` (el "Ver todos" del portal) se ignora si la tienda prendio
    ``suggested_slots_only`` (decision de Mateo, 2026-11-17): devuelve la
    grilla filtrada, la misma que sin el parametro.
    """
    search_date = _public_availability_date(date)

    async with tenant_bypass(db):
        # F3-02 (R1-01): la tienda en columnas, una sentencia. Con el cache
        # caliente es lo unico que toca la base para un dia de los proximos
        # 30; uno lejano suma UNA (la regla de la sena, abajo). Con el frio,
        # sus reglas (antelacion y buffer) viajan a la grilla y no se vuelven
        # a leer.
        store = await PublicRepository(db).get_store_ref(store_public_id)
        if not store:
            raise StoreNotFoundException(identifier=store_public_id)
        # De lectura: sin el flag (``require_selection_size``).
        require_selection_size(extra_service_id)
        # Un dia a mas de 30 que el alta rechazaria por la sena (decision de
        # Mateo, 2026-10-20) no se ofrece: una sentencia, solo para un dia
        # lejano, antes del cache (que no lo guarda).
        if await far_day_closed_by_deposit(
            db,
            store_id=store.id,
            service_public_ids=[service_id, *extra_service_id],
            day=search_date,
        ):
            return []
        return list(
            await AvailabilityService(db, availability_cache).get_available_slots(
                store.id,
                service_id,
                search_date,
                force_all=force_all and not store.suggested_slots_only,
                hide_private_reasons=True,
                store_rules=StoreRules(
                    notice_hours=store.min_booking_notice_hours,
                    buffer_minutes=store.buffer_minutes or 0,
                ),
                extra_service_public_ids=extra_service_id,
            )
        )


@router.get("/deposit/preview", response_model=PublicDepositPreviewResponse)
async def preview_public_deposit(
    request: Request,
    store_public_id: PublicIdQuery,
    service_id: PublicIdQuery,
    starts_at: datetime,
    client_phone: Annotated[str | None, Query(min_length=6, max_length=30)] = None,
    promotion_code: Annotated[str | None, Query(min_length=3, max_length=30)] = None,
    addon: AddonQuery = [],
    extra_service_id: ExtraServiceQuery = [],
    client_token: ClientTokenHeader = None,
    db: AsyncSession = Depends(get_db),
) -> PublicDepositPreviewResponse:
    """La sena real antes de confirmar: misma regla que el alta.

    Sin esto el front inferia "hay sena" desde los campos crudos del servicio
    y divergia en cuanto la tienda configuraba un recargo.

    El historial del cliente SOLO entra si el OTP se verifico contra el email
    que ESA ficha tiene guardado: sin esa guarda el endpoint era un oraculo
    anonimo que decia, por telefono, si era cliente y si tenia ausencias
    (2026-09-11), y con el predicado viejo bastaba pedir el codigo al email
    propio para abrirlo igual (2026-09-20). Y exige el token de quien verifico:
    sin el, la verificacion de otro abria su historial (2026-10-14).

    ``addon`` (repetible, ``<id>:<cantidad>``): los adicionales elegidos. La
    sena sale sobre el total (servicio + adicionales, con la promo aplicada a
    esa suma) con la misma funcion que el alta; uno que ya no es del servicio
    es 422 ``ADDON_UNAVAILABLE``.

    ``extra_service_id`` (repetible, 2026-10-16): los demas servicios, como
    en el alta (``_preview_quote``); la sena es ``decide_selection``.
    """
    telefono = re.sub(r"[\s\-\(\)\+]", "", client_phone) if client_phone else ""
    await enforce_rate_limit(
        request,
        "public:deposit:preview",
        settings.RATE_LIMIT_PUBLIC_READ_PER_MINUTE,
        subject=f"{store_public_id}:{telefono}",
    )
    async with tenant_bypass(db):
        repo = PublicRepository(db)
        store = await repo.get_store_by_public_id(store_public_id)
        if not store:
            raise StoreNotFoundException(identifier=store_public_id)
        service = await repo.get_service_by_public_id(service_id)
        if not service or service.store_id != store.id:
            raise ServiceNotFoundException(identifier=service_id)

        services, quote, addons, price = await _preview_quote(
            db, repo, store, service, extra_service_id, addon, promotion_code
        )
        history = await _preview_history(db, repo, store.id, telefono, client_token)
        starts_at_utc = (
            starts_at if starts_at.tzinfo else starts_at.replace(tzinfo=timezone.utc)
        )
        decision = decide_selection(
            services, store, price=price, starts_at=starts_at_utc, history=history
        ).decision
        deposit_mode = selection_deposit_mode(services)
        # Atajo de ``deposit_channels_for``: sin sena obligatoria no se lee la
        # config de MP (los canales no deciden nada).
        channels = await deposit_channels_for(db, store, deposit_mode=deposit_mode)
        # La regla de la reserva lejana (decision de Mateo, 2026-10-20), con
        # las mismas funciones que el alta: el cliente la ve antes de reservar.
        lejana = is_far_booking(starts_at_utc)
        return PublicDepositPreviewResponse(
            amount=float(decision.amount),
            base_amount=float(decision.base_amount),
            extra_percent=decision.extra_percent,
            reasons=list(decision.reasons),
            price=float(price),
            payments_enabled=channels.payments_enabled,
            # La misma regla que el alta (``deposit_channels``): sin WhatsApp
            # usable, la sena obligatoria solo se paga por MP.
            online_payment_mandatory=online_payment_mandatory(
                channels=channels,
                deposit_amount=decision.amount,
                deposit_mode=deposit_mode,
                allow_manual_coordination=store.allow_manual_coordination,
                far_booking=lejana,
            ),
            addons_amount=float(addons.total),
            extra_services_amount=float(quote.amount),
            far_booking=lejana,
            booking_blocked_code=booking_blocked_code(
                channels=channels,
                deposit_amount=decision.amount,
                deposit_mode=deposit_mode,
                allow_manual_coordination=store.allow_manual_coordination,
                far_booking=lejana,
            ),
        )


async def _preview_history(
    db: AsyncSession,
    repo: PublicRepository,
    store_id: str,
    telefono: str,
    client_token: str | None,
) -> ClientHistory:
    """El historial del cliente para el preview, SOLO con el contacto
    verificado por quien pregunta (ver ``preview_public_deposit``)."""
    if telefono and await OtpService(db).is_self_service_allowed(
        store_id=store_id, phone=telefono, client_token=client_token
    ):
        return await repo.get_client_history(store_id, telefono)
    return UNKNOWN_HISTORY


def _list_price(service: Service) -> Decimal:
    return Decimal(str(service.price or 0))


async def _preview_quote(
    db: AsyncSession,
    repo: PublicRepository,
    store: Store,
    service: Service,
    extra_service_ids: list[str],
    addon: list[str],
    promotion_code: str | None,
) -> tuple[tuple[Service, ...], ExtraServices, AddonsQuote, Decimal]:
    """Servicios, extras, adicionales y total con la promo del preview de la
    sena: las mismas validaciones y funciones que el alta
    (``resolve_extra_services``, ``quote_addons``, ``gross_total``)."""
    extras = await resolve_extra_services(repo, store, service, extra_service_ids)
    quote = price_extra_services(extras)
    addons = await quote_addons(db, service, _parse_addons(addon), extras)
    price = await _preview_total(
        db,
        store,
        service,
        promotion_code,
        gross_total(_list_price(service), quote, addons),
    )
    return (service, *extras), quote, addons, price


def _parse_addons(raw: list[str]) -> list[AddonChoice]:
    """``<id>:<cantidad>`` ya validado por el patron de ``AddonQuery``. Una
    cantidad fuera de rango la rechaza la cotizacion (``ADDON_UNAVAILABLE``)."""
    choices = []
    for item in raw:
        addon_id, _, quantity = item.rpartition(":")
        choices.append(AddonChoice(addon_id, int(quantity)))
    return choices


async def _preview_total(
    db: AsyncSession,
    store: Store,
    service: Service,
    promotion_code: str | None,
    gross_price: Decimal,
) -> Decimal:
    """Servicios + adicionales con la promo, si el codigo vale: la misma
    cotizacion que el alta (``quote_promotion`` sobre el total)."""
    if promotion_code:
        _promotion, quote, _error = await quote_promotion(
            db,
            store_id=store.id,
            service=service,
            code=promotion_code,
            base_amount=gross_price,
        )
        if quote:
            return quote.final_amount
    return gross_price


@router.get("/promotions/preview", response_model=PublicPromotionPreviewResponse)
async def preview_public_promotion(
    store_public_id: PublicIdQuery,
    service_id: PublicIdQuery,
    code: Annotated[str, Query(min_length=3, max_length=30)],
    addon: AddonQuery = [],
    extra_service_id: ExtraServiceQuery = [],
    db: AsyncSession = Depends(get_db),
) -> PublicPromotionPreviewResponse:
    """La promo sobre el total de la reserva: servicio + adicionales elegidos
    (``addon`` repetible, ``<id>:<cantidad>``; decision de Mateo 2026-10-15).
    Sin ``addon``, sobre el servicio solo, como antes. ``extra_service_id``
    (repetible, 2026-10-16) suma los demas servicios del turno a esa base."""
    async with tenant_bypass(db):
        repo = PublicRepository(db)
        store = await repo.get_store_by_public_id(store_public_id)
        if not store:
            raise StoreNotFoundException(identifier=store_public_id)
        service = await repo.get_service_by_public_id(service_id)
        if not service or service.store_id != store.id:
            raise ServiceNotFoundException(identifier=service_id)

        extras = await resolve_extra_services(repo, store, service, extra_service_id)
        addons = await quote_addons(db, service, _parse_addons(addon), extras)
        _promotion, quote, error = await quote_promotion(
            db,
            store_id=store.id,
            service=service,
            code=code,
            base_amount=gross_total(
                _list_price(service), price_extra_services(extras), addons
            ),
        )
        if not quote:
            raise ValidationException(error or "Promocion invalida")

        return PublicPromotionPreviewResponse(
            code=quote.code,
            title=quote.title,
            promotion_type=quote.promotion_type,
            base_amount=float(quote.base_amount),
            discount_amount=float(quote.discount_amount),
            final_amount=float(quote.final_amount),
        )


@router.post("/otp/request")
async def request_public_otp(
    request: Request,
    data: OtpRequestPayload,
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    await enforce_rate_limit(
        request,
        "public:otp:request",
        settings.RATE_LIMIT_PUBLIC_WRITE_PER_MINUTE,
        subject=f"{data.store_public_id}:{data.phone}",
    )
    async with tenant_bypass(db):
        repo = PublicRepository(db)
        store = await repo.get_store_by_public_id(data.store_public_id)
        if not store:
            raise StoreNotFoundException(identifier=data.store_public_id)
        return await OtpService(db).request_code(
            store_id=store.id,
            phone=data.phone,
            channel=data.channel,
            email=str(data.email) if data.email else None,
            store_name=store.name,
            # AUD2-B4-06: a la cola, no a un BackgroundTask. El
            # BackgroundTask no salia del proceso: el SMTP corria dentro de
            # la misma llamada ASGI y retenia el slot hasta 10 s por pedido,
            # sin rastro durable ante un reinicio.
            schedule_dispatch=enqueue_otp_email,
        )


@router.post("/otp/verify")
async def verify_public_otp(
    request: Request,
    data: OtpVerifyPayload,
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    await enforce_rate_limit(
        request,
        "public:otp:verify",
        settings.RATE_LIMIT_PUBLIC_WRITE_PER_MINUTE,
        subject=f"{data.store_public_id}:{data.phone}",
    )
    async with tenant_bypass(db):
        repo = PublicRepository(db)
        store = await repo.get_store_by_public_id(data.store_public_id)
        if not store:
            raise StoreNotFoundException(identifier=data.store_public_id)
        return await OtpService(db).verify_code(
            store_id=store.id, phone=data.phone, code=data.code
        )


@router.post(
    "/appointments",
    response_model=PublicBookingResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_public_booking(
    request: Request,
    data: PublicBookingCreate,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    availability_cache: Redis = Depends(get_availability_cache),
    client_token: ClientTokenHeader = None,
) -> PublicBookingResponse:
    """Reserva desde el portal. La transaccion es de ``PublicBookingService``.

    Aca queda HTTP: rate limit, bypass de tenant (el mismo alcance de antes:
    todo el caso de uso) e idempotencia (reserva, liberacion ante cualquier
    error y replay). B1-12.
    """
    await enforce_rate_limit(
        request,
        "public:booking:create",
        settings.RATE_LIMIT_PUBLIC_WRITE_PER_MINUTE,
        subject=f"{data.client_phone}:{data.service_id}",
    )
    idempotency_key = data.idempotency_key or _public_booking_idempotency_key(data)
    cache_key = _booking_cache_key(data, idempotency_key)
    fingerprint = _booking_fingerprint(data)
    async with tenant_bypass(db):
        # La guarda va FUERA del try (AUD2-B1-07, patron de
        # ``appointments/router.py``): si levanta
        # ``IdempotencyInProgressException`` la clave es de OTRA peticion en
        # vuelo y el ``except`` de abajo le borraba el ``PROCESSING``, con lo
        # que una tercera peticion entraba al alta en paralelo. Solo se libera
        # la clave que ESTA peticion adquirio.
        cached = await idempotency_guard(cache_key, redis)
        if cached:
            return await PublicBookingService(db, availability_cache).replay_booking(
                await read_reference(cache_key, cached, redis),
                data,
                idempotency_key,
                request=fingerprint,
                client_token=client_token,
            )
        try:
            response = await PublicBookingService(db, availability_cache).book(
                data,
                idempotency_key,
                client_token=client_token,
                # Para la cuota diaria por IP y tienda (S3); no se persiste.
                client_ip=client_ip_from_request(request),
            )
        except Exception:
            await idempotency_release(cache_key, redis)
            raise
        await _save_reference(cache_key, response, fingerprint, redis)
        return response


@router.get(
    "/payments/{payment_public_id}/status",
    response_model=PublicPaymentStatusResponse,
)
async def get_public_payment_status(
    payment_public_id: PublicIdPath,
    request: Request,
    store_public_id: PublicIdQuery,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> PublicPaymentStatusResponse:
    await enforce_rate_limit(
        request,
        "public:payment:status",
        settings.RATE_LIMIT_PUBLIC_READ_PER_MINUTE,
        subject=f"{store_public_id}:{payment_public_id}",
    )
    async with tenant_bypass(db):
        result = await db.execute(
            select(Payment, Appointment)
            .join(Appointment, Appointment.id == Payment.appointment_id)
            .join(Store, Store.id == Payment.store_id)
            .where(
                Payment.id == payment_public_id,
                Store.public_id == store_public_id,
                Payment.store_id == Appointment.store_id,
            )
        )
        row = result.first()
        if not row:
            raise AppointmentNotFoundException(public_id=payment_public_id)
        payment, appointment = row
        if wants_on_demand_reconciliation(payment):
            # F1-21: "pague y sigue pendiente". Despues de la respuesta: el
            # poll no espera ni a Redis ni al broker.
            background_tasks.add_task(
                request_on_demand_reconciliation, redis, payment.id
            )
        return PublicPaymentStatusResponse(
            payment_public_id=payment.id,
            appointment_public_id=appointment.public_id,
            payment_status=payment.status,
            appointment_status=appointment.status,
            amount=float(payment.amount),
            currency=payment.currency,
            starts_at=appointment.starts_at,
        )


CLIENT_HISTORY_DEFAULT_LIMIT = 50
CLIENT_HISTORY_MAX_LIMIT = 200


def _client_item(
    appt: Appointment,
    cancellation_hours: int,
    *,
    paid: bool,
    live_charge_provider: str | None,
) -> ClientAppointmentItem:
    """Un turno del historial con lo que el cliente puede hacer con el.

    Los flags salen de las MISMAS reglas que las acciones
    (``client_cancel_denial`` / ``client_reschedule_denial`` y el grafo de
    estados): antes se repetian a mano, ``can_reschedule`` era ``can_cancel``
    y "Cambiar"/"Cancelar" aparecian en turnos con pago pendiente o
    acreditado que la accion rebotaba con 409.
    """
    vigente = client_may_leave(appt)
    return ClientAppointmentItem(
        public_id=appt.public_id,
        # Servicio y profesional ya vienen en el JOIN del historial: sin
        # consultas extra (regla 12).
        service_id=appt.service.public_id,
        service_name=appt.service.name,
        staff_id=appt.staff.public_id,
        staff_name=appt.staff.display_name,
        starts_at=appt.starts_at,
        ends_at=appt.ends_at,
        status=appt.status,
        notes=appt.notes,
        custom_fields=appt.intake_answers or {},
        extra_services=extra_service_items(appt.extra_services_snapshot),
        services_label=services_label(appt.service.name, appt.extra_services_snapshot),
        can_cancel=vigente
        and client_cancel_denial(
            appt,
            cancellation_hours=cancellation_hours,
            live_charge_provider=live_charge_provider,
        )
        is None,
        can_reschedule=vigente
        and client_reschedule_denial(
            appt,
            cancellation_hours=cancellation_hours,
            paid=paid,
            live_charge_provider=live_charge_provider,
        )
        is None,
    )


@router.get(
    "/client/{store_public_id}/{phone}/appointments",
    response_model=ClientAppointmentsResponse,
)
async def get_client_appointments(
    request: Request,
    store_public_id: PublicIdPath,
    phone: Annotated[str, Path(min_length=6, max_length=30)],
    # F3-09 (R1-09): aditivo. Antes devolvia la historia completa del
    # cliente; ahora los ``limit`` turnos mas recientes (regla 9: ge y le).
    limit: Annotated[int, Query(ge=1, le=CLIENT_HISTORY_MAX_LIMIT)] = (
        CLIENT_HISTORY_DEFAULT_LIMIT
    ),
    client_token: ClientTokenHeader = None,
    db: AsyncSession = Depends(get_db),
) -> ClientAppointmentsResponse:
    phone = re.sub(r"[\s\-\(\)\+]", "", phone)
    await enforce_rate_limit(
        request,
        "public:client:appointments",
        settings.RATE_LIMIT_PUBLIC_READ_PER_MINUTE,
        subject=f"{store_public_id}:{phone}",
    )
    async with tenant_bypass(db):
        repo = PublicRepository(db)
        store = await repo.get_store_ref(store_public_id)
        if not store:
            raise StoreNotFoundException(identifier=store_public_id)

        await _require_recent_client_otp(
            db, store_id=store.id, phone=phone, client_token=client_token
        )

        client = await repo.get_client_by_phone(store.id, phone)
        if not client:
            raise AppException(
                message="No se encontraron turnos para ese número de teléfono",
                http_status=404,
                error_code="CLIENT_APPOINTMENTS_NOT_FOUND",
            )

        # Con el pago acreditado y el cobro vivo de cada turno en el mismo SELECT.
        filas = await repo.get_client_appointments(client.id, store.id, limit=limit)
        items = [
            _client_item(
                appt,
                store.cancellation_hours,
                paid=paid,
                live_charge_provider=vivo,
            )
            for appt, paid, vivo in filas
        ]

        return ClientAppointmentsResponse(
            client_name=client.full_name or "Cliente",
            client_phone=phone,
            appointments=items,
        )


@router.patch(
    "/client/appointments/{public_id}/cancel", response_model=PublicBookingResponse
)
async def client_cancel_appointment(
    public_id: PublicIdPath,
    request: Request,
    data: ClientCancelRequest,
    db: AsyncSession = Depends(get_db),
    availability_cache: Redis = Depends(get_availability_cache),
    client_token: ClientTokenHeader = None,
) -> PublicBookingResponse:
    """El cliente cancela su turno; la transaccion es del service (B1-12)."""
    await enforce_rate_limit(
        request,
        "public:client:cancel",
        settings.RATE_LIMIT_PUBLIC_WRITE_PER_MINUTE,
        subject=f"{public_id}:{data.phone}",
    )
    async with tenant_bypass(db):
        return await PublicBookingService(db, availability_cache).cancel_by_client(
            public_id, data, client_token
        )


@router.patch(
    "/client/appointments/{public_id}/reschedule", response_model=PublicBookingResponse
)
async def client_reschedule_appointment(
    public_id: PublicIdPath,
    request: Request,
    data: ClientRescheduleRequest,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    availability_cache: Redis = Depends(get_availability_cache),
    client_token: ClientTokenHeader = None,
) -> PublicBookingResponse:
    """El cliente reprograma su turno; la transaccion es del service (B1-12).

    Aca quedan el rate limit, el bypass de tenant (mismo alcance que antes) y
    la idempotencia: reserva antes del lock, liberacion ante cualquier error y
    replay.
    """
    await enforce_rate_limit(
        request,
        "public:client:reschedule",
        settings.RATE_LIMIT_PUBLIC_WRITE_PER_MINUTE,
        subject=f"{public_id}:{data.phone}",
    )
    cache_key = _reschedule_cache_key(public_id, data)
    fingerprint = _reschedule_fingerprint(public_id, data)
    async with tenant_bypass(db):
        # La guarda va FUERA del try: ver ``create_public_booking``
        # (AUD2-B1-07). Solo se libera la clave que ESTA peticion adquirio.
        cached = await idempotency_guard(cache_key, redis)
        if cached:
            return await PublicBookingService(db, availability_cache).replay_reschedule(
                await read_reference(cache_key, cached, redis),
                data,
                request=fingerprint,
                client_token=client_token,
            )
        try:
            response = await PublicBookingService(
                db, availability_cache
            ).reschedule_by_client(public_id, data, client_token)
        except Exception:
            await idempotency_release(cache_key, redis)
            raise
        await _save_reference(cache_key, response, fingerprint, redis)
        return response
