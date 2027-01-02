"""
Router de Turnos.

Responsabilidad única: recibir requests HTTP, delegar al AppointmentService
y serializar la respuesta. Sin lógica de negocio.
"""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, AsyncGenerator, List, Optional, TypedDict, cast

from fastapi import Depends, Path, Query, status
from pydantic import StringConstraints
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from core.availability_cache import AvailabilityCacheClient
from core.router import CanonicalAPIRouter
from core.database import get_db, tenant_bypass
from core.exceptions import PermissionDeniedException, ValidationException
from core.idempotency import (
    OperationReference,
    idempotency_guard,
    idempotency_release,
    idempotency_save,
    read_reference,
    request_fingerprint,
)
from core.keyset import (
    CURSOR_MAX_LENGTH,
    InvalidCursorError,
    decode_asc_cursor,
    decode_cursor,
    encode_asc_cursor,
    encode_cursor,
)
from core.redis import get_availability_cache, get_redis
from core.roles import (
    ROLE_PROFESSIONAL,
    STORE_MANAGERS,
    canonical_role,
    has_any_role,
    require_roles,
)
from core.validation import PUBLIC_ID_PATTERN, GridDay, LocalDay
from modules.appointments.availability import AvailabilityService
from modules.appointments.guards import internal_notes_for
from modules.appointments.model import Appointment, AppointmentStatus
from modules.appointments.repository import (
    AppointmentRepository,
    AppointmentSearchRow,
    SearchCharge,
    SearchKey,
)
from modules.appointments.schemas import (
    RECENT_PORTAL_HOURS_DEFAULT,
    RECENT_PORTAL_HOURS_MAX,
    AppointmentAddonItem,
    AppointmentCreate,
    AppointmentExtraServiceItem,
    AppointmentFilterParams,
    AppointmentListItem,
    AppointmentNotesStaffUpdate,
    AppointmentRemainderPayment,
    AppointmentReschedule,
    AppointmentResponse,
    AppointmentSearchResponse,
    AppointmentSearchResult,
    BulkCancelRequest,
    BulkCancelResponse,
    BulkCancelSkipped,
    RecentPortalAppointment,
    RecentPortalResponse,
)
from modules.appointments.service import AppointmentBookPayload, AppointmentService
from modules.auth.dependencies import (
    get_current_staff,
    get_current_user,
    get_optional_current_user,
)
from modules.notifications.tasks import is_deliverable_email
from modules.payments.deposit_channels import DepositChannel, channel_for

# NOTA: use public_api as the stable runtime import path for public booking data access.
from modules.public_api.repository import PublicRepository
from modules.public_api.service import require_public_availability_day
from modules.services.addons import lines_from_snapshot
from modules.services.selection import (
    EXTRA_SERVICES_INPUT_MAX,
    services_label,
    snapshot_items,
)
from modules.services.selection_errors import require_selection_size
from modules.users.model import User, UserRole

router = CanonicalAPIRouter(prefix="/appointments", tags=["Appointments"])
PublicIdPath = Annotated[
    str, Path(min_length=1, max_length=64, pattern=PUBLIC_ID_PATTERN)
]
PublicIdQuery = Annotated[
    str, Query(min_length=1, max_length=64, pattern=PUBLIC_ID_PATTERN)
]
# Servicios extra del turno (2026-10-16): repetible, con el tope duro de la
# entrada; el de producto lo aplica ``require_selection_size``.
ExtraServiceQuery = Annotated[
    list[
        Annotated[
            str,
            StringConstraints(min_length=1, max_length=64, pattern=PUBLIC_ID_PATTERN),
        ]
    ],
    Query(max_length=EXTRA_SERVICES_INPUT_MAX),
]
PendingDepositsQuery = Annotated[
    bool,
    Query(
        description=(
            "true: solo turnos con la seña pendiente, por vencimiento ascendente "
            "(sin vencimiento, al final). No disponible para recepción (403)."
        )
    ),
]


# ---------------------------------------------------------------------------
# Helpers de inyección
# ---------------------------------------------------------------------------

from core.uow import AsyncSqlAlchemyUnitOfWork


async def get_uow(
    db: AsyncSession = Depends(get_db),
) -> AsyncGenerator[AsyncSqlAlchemyUnitOfWork, None]:
    uow = AsyncSqlAlchemyUnitOfWork(db)
    async with uow:
        yield uow


def get_appointment_service(
    uow: AsyncSqlAlchemyUnitOfWork = Depends(get_uow),
    availability_cache: Redis = Depends(get_availability_cache),
) -> AppointmentService:
    return AppointmentService(
        uow=uow, cache=cast(AvailabilityCacheClient, availability_cache)
    )


def _as_seen_by(user: User, response: AppointmentResponse) -> AppointmentResponse:
    """La respuesta con la nota interna solo si a ``user`` le toca (#408).

    Se aplica al responder: el service devuelve el turno con la nota.
    """
    visible = internal_notes_for(
        user, staff_id=response.staff_id, notes=response.notes_staff
    )
    return response.model_copy(update={"notes_staff": visible})


def _to_appointment_response(
    appointment: Appointment, user: User
) -> AppointmentResponse:
    service = appointment.service
    staff = appointment.staff
    return AppointmentResponse(
        public_id=appointment.public_id,
        service_id=service.public_id if service else str(appointment.service_id),
        staff_id=staff.public_id if staff else str(appointment.staff_id),
        starts_at=appointment.starts_at,
        ends_at=appointment.ends_at,
        status=AppointmentStatus(appointment.status),
        notes=appointment.notes,
        notes_staff=internal_notes_for(
            user, staff_id=appointment.staff_id, notes=appointment.notes_staff
        ),
        intake_answers=appointment.intake_answers or {},
        cancelled_at=appointment.cancelled_at,
        completed_at=appointment.completed_at,
    )


def _extra_service_items(snapshot: object) -> list[AppointmentExtraServiceItem]:
    """Los servicios extra congelados del turno (2026-10-16)."""
    return [
        AppointmentExtraServiceItem(
            public_id=public_id, name=name, duration_minutes=minutes
        )
        for public_id, name, minutes in snapshot_items(snapshot)
    ]


def _addon_items(snapshot: object) -> list[AppointmentAddonItem]:
    """Los adicionales congelados del turno, sin importes (agenda)."""
    return [
        AppointmentAddonItem(
            name=str(line.get("name", "")), quantity=int(line.get("quantity", 0))
        )
        for line in lines_from_snapshot(snapshot)
    ]


# ---------------------------------------------------------------------------
# Agenda diaria
# ---------------------------------------------------------------------------


@router.get("/", response_model=list[AppointmentListItem])
async def list_appointments_by_date(
    date: LocalDay,
    user: User = Depends(get_current_staff),
    db: AsyncSession = Depends(get_db),
) -> list[AppointmentListItem]:
    """Lista turnos por fecha para la agenda del día."""
    repo = AppointmentRepository(db)
    rows = await repo.get_by_date(date, user.store_id)
    # El telefono del cliente solo lo ve un administrador (dato personal).
    show_phone = has_any_role(user, STORE_MANAGERS)
    return [
        AppointmentListItem(
            public_id=appointment.public_id,
            service_id=service.public_id,
            service_name=service.name,
            staff_id=staff.public_id,
            staff_name=staff.display_name,
            client_name=client.full_name or client.email,
            client_phone=client.phone if show_phone else None,
            starts_at=appointment.starts_at,
            ends_at=appointment.ends_at,
            status=AppointmentStatus(appointment.status),
            notes=appointment.notes,
            intake_answers=appointment.intake_answers or {},
            addons=_addon_items(appointment.addons_snapshot),
            extra_services=_extra_service_items(appointment.extra_services_snapshot),
            services_label=services_label(
                service.name, appointment.extra_services_snapshot
            ),
        )
        for appointment, service, staff, client in rows
    ]


# ---------------------------------------------------------------------------
# Disponibilidad
# ---------------------------------------------------------------------------


@router.get("/availability")
async def get_availability(
    service_id: PublicIdQuery,
    date: GridDay,
    extra_service_id: ExtraServiceQuery = [],
    user: User | None = Depends(get_optional_current_user),
    db: AsyncSession = Depends(get_db),
    availability_cache: Redis = Depends(get_availability_cache),
) -> list[object]:
    """Consulta slots disponibles para un servicio en una fecha.

    Sin token la respuesta es la del portal: un bloqueo sale como "No
    disponible" y nunca con el motivo que tipeo el duenio (AUD2-B1-04).

    ``extra_service_id`` (repetible, 2026-10-16): los demas servicios del
    turno, con las mismas reglas que ``/public/availability``: tope de
    cantidad y de duracion, sin el flag (es de lectura).
    """
    svc = AvailabilityService(db, availability_cache)
    if user is None:
        # Anonima = disponibilidad publica por otra puerta (mismas claves de
        # cache que /public/availability): el mismo horizonte de F1-11.
        require_public_availability_day(date)
        async with tenant_bypass(db):
            repo = PublicRepository(db)
            service = await repo.get_service_by_public_id(service_id)
            if not service:
                return []
            require_selection_size(extra_service_id)
            # El motivo de un bloqueo es un dato personal del profesional y
            # esta ruta es anonima (el service_id sale de /public/services):
            # regla 20, mismo criterio que public_api/router.py.
            return list(
                await svc.get_available_slots(
                    service.store_id,
                    service_id,
                    date,
                    hide_private_reasons=True,
                    extra_service_public_ids=extra_service_id,
                )
            )

    require_selection_size(extra_service_id)
    return list(
        await svc.get_available_slots(
            user.store_id, service_id, date, extra_service_public_ids=extra_service_id
        )
    )


# ---------------------------------------------------------------------------
# Reservar turno
# ---------------------------------------------------------------------------


@router.post(
    "/", response_model=AppointmentResponse, status_code=status.HTTP_201_CREATED
)
async def book_appointment(
    data: AppointmentCreate,
    user: User = Depends(get_current_staff),
    svc: AppointmentService = Depends(get_appointment_service),
    redis: Redis = Depends(get_redis),
) -> AppointmentResponse:
    """
    Reserva un turno con:
    - Idempotencia (X-Idempotency-Key).
    - Control de concurrencia pesimista.
    - Verificación de bloqueos de agenda.
    - Auditoría automática.
    - Notificación de confirmación por email.

    Con ``client_name`` + ``client_phone`` el turno es para ese cliente
    (FF-04): ver ``_book_for_client``.
    """
    if data.for_client:
        return await _book_for_client(data, user, svc, redis)

    # Idempotencia, por tienda (ver ``_panel_cache_key``).
    cache_key = _panel_cache_key("panel", user.store_id, data.idempotency_key)
    request = _booking_fingerprint("panel", data)
    cached = await idempotency_guard(cache_key, redis)
    if cached:
        replayed = await svc.replayed(
            await read_reference(cache_key, cached, redis),
            actor=user,
            request=request,
            idempotency_key=data.idempotency_key,
            starts_at=data.starts_at,
            own_booking=True,
        )
        return _to_appointment_response(replayed, user)

    try:
        appointment, service, staff = await svc.book(
            data=cast(AppointmentBookPayload, data.model_dump()),
            store_id=user.store_id,
            actor=user,
        )
    except Exception:
        await idempotency_release(cache_key, redis)
        raise

    payload = AppointmentResponse(
        public_id=appointment.public_id,
        service_id=service.public_id,
        staff_id=staff.public_id,
        starts_at=appointment.starts_at,
        ends_at=appointment.ends_at,
        status=AppointmentStatus(appointment.status),
        notes=appointment.notes,
        notes_staff=appointment.notes_staff,
        intake_answers=appointment.intake_answers or {},
    )
    await _save_reference(cache_key, appointment, user, request, redis)
    return _as_seen_by(user, payload)


def _panel_cache_key(kind: str, store_id: str, key: str) -> str:
    """Clave de Redis de una mutacion del panel: SIEMPRE con la tienda.

    La cadena del llamador sola era una clave global (``idempotency:{key}``):
    la misma mandada desde otra tienda devolvia la respuesta cacheada ajena
    (turno, horario, notas). Mismo criterio que AUD2-B1-06 en el portal. El
    turno guarda la clave original: el unico de ``appointments.idempotency_key``
    sigue siendo la ultima defensa (revision de perf/f4-back, 2026-09-24).
    """
    return f"{kind}:{store_id}:{key}"


def _booking_fingerprint(kind: str, data: AppointmentCreate) -> str:
    return request_fingerprint(
        kind, data.model_dump(mode="json", exclude={"idempotency_key"})
    )


async def _save_reference(
    cache_key: str, appointment: Appointment, user: User, request: str, redis: Redis
) -> None:
    """Deja la operacion repetible sin guardar datos del turno (#415)."""
    reference = OperationReference(
        public_id=appointment.public_id,
        store_id=appointment.store_id,
        subject_id=user.id,
        request=request,
    )
    await idempotency_save(cache_key, reference.to_cache(), redis)


def _panel_booking_staff(user: User, data: AppointmentCreate) -> str | None:
    """Quien puede cargar que turno para un cliente (FF-04). 403 si no.

    - Admin y recepcion: cualquier profesional de la tienda, o "cualquiera".
    - Profesional: solo en su propia agenda (``Staff.id == User.id``, como
      acota reportes); sin ``staff_id`` se asume el suyo.
    - ``allow_outside_schedule``: solo el admin (``STORE_MANAGERS``).
    - ``client_id``: solo el admin, el unico que puede buscar fichas.
    """
    if data.client_id is not None:
        require_roles(
            user,
            STORE_MANAGERS,
            "Solo el dueno o administrador puede elegir la ficha del cliente",
        )
    if data.allow_outside_schedule:
        require_roles(
            user,
            STORE_MANAGERS,
            "Solo el dueno o administrador puede cargar un turno fuera de horario",
        )
    if canonical_role(user) != ROLE_PROFESSIONAL:
        return data.staff_id
    if data.staff_id not in (None, user.id):
        raise PermissionDeniedException("reservar en la agenda de otro profesional")
    return str(user.id)


async def _book_for_client(
    data: AppointmentCreate,
    user: User,
    svc: AppointmentService,
    redis: Redis,
) -> AppointmentResponse:
    """Alta del panel para un cliente (FF-04). La clave de idempotencia va
    namespaceada por tienda (patron de AUD2-B1-06): la misma cadena mandada
    desde otra tienda no devuelve este turno."""
    staff_id = _panel_booking_staff(user, data)
    cache_key = _panel_cache_key("panel-client", user.store_id, data.idempotency_key)
    request = _booking_fingerprint("panel-client", data)
    cached = await idempotency_guard(cache_key, redis)
    if cached:
        replayed = await svc.replayed(
            await read_reference(cache_key, cached, redis),
            actor=user,
            request=request,
            idempotency_key=data.idempotency_key,
            starts_at=data.starts_at,
        )
        return _to_appointment_response(replayed, user)
    try:
        appointment, service, staff = await svc.book_for_client(
            data={
                "service_id": data.service_id,
                "staff_id": staff_id,
                "starts_at": data.starts_at,
                "notes": data.notes,
                "idempotency_key": data.idempotency_key,
                "client_name": str(data.client_name),
                "client_phone": str(data.client_phone),
                "client_email": str(data.client_email) if data.client_email else None,
                "client_id": data.client_id,
                "allow_outside_schedule": data.allow_outside_schedule,
            },
            store_id=user.store_id,
            actor=user,
        )
    except Exception:
        await idempotency_release(cache_key, redis)
        raise
    payload = AppointmentResponse(
        public_id=appointment.public_id,
        service_id=service.public_id,
        staff_id=staff.public_id,
        starts_at=appointment.starts_at,
        ends_at=appointment.ends_at,
        status=AppointmentStatus(appointment.status),
        notes=appointment.notes,
        notes_staff=appointment.notes_staff,
        intake_answers=appointment.intake_answers or {},
    )
    await _save_reference(cache_key, appointment, user, request, redis)
    return _as_seen_by(user, payload)


# ---------------------------------------------------------------------------
# Cambios de estado (solo ADMIN / STAFF)
# ---------------------------------------------------------------------------


@router.patch("/{public_id}/cancel", response_model=AppointmentResponse)
async def cancel_appointment(
    public_id: PublicIdPath,
    user: User = Depends(get_current_user),
    svc: AppointmentService = Depends(get_appointment_service),
) -> AppointmentResponse:
    """Cancela un turno de la tienda desde el panel.

    El rol cliente no inicia sesión: cancela por
    ``/public/client/appointments/{id}/cancel``. Verifica rol y titularidad
    (D-20260929-03): admin y recepcion cancelan cualquier turno de la tienda;
    el profesional, solo los de su agenda (403 si no). Un turno que ya empezo
    no se cancela: 409 ``APPOINTMENT_ALREADY_STARTED`` (D-20260929-05).
    """
    appointment = await svc.cancel(public_id=public_id, actor=user)
    return _to_appointment_response(appointment, user)


# ---------------------------------------------------------------------------
# Limpieza de reservas del portal (S6, paquete antiabuso, 2026-10-22)
# ---------------------------------------------------------------------------


@router.get("/recent-portal", response_model=RecentPortalResponse)
async def list_recent_portal_bookings(
    hours: int = Query(RECENT_PORTAL_HOURS_DEFAULT, ge=1, le=RECENT_PORTAL_HOURS_MAX),
    user: User = Depends(get_current_user),
    svc: AppointmentService = Depends(get_appointment_service),
) -> RecentPortalResponse:
    """Turnos futuros activos que entraron por el portal en las ultimas
    ``hours`` horas (1..168, 72 por defecto), el mas nuevo primero. Solo el
    dueno/administrador de la tienda."""
    require_roles(
        user,
        STORE_MANAGERS,
        "Solo el dueno o administrador de la tienda puede ver las reservas del portal",
    )
    filas, truncated = await svc.recent_portal(actor=user, hours=hours)
    return RecentPortalResponse(
        items=[
            RecentPortalAppointment(
                public_id=fila.id,
                client_name=fila.client_name,
                client_phone=fila.client_phone,
                service_name=services_label(
                    fila.service_name, fila.extra_services_snapshot
                ),
                staff_name=fila.staff_name,
                starts_at=fila.starts_at,
                created_at=fila.created_at,
                status=AppointmentStatus(fila.status),
            )
            for fila in filas
        ],
        truncated=truncated,
    )


@router.post("/bulk-cancel", response_model=BulkCancelResponse)
async def bulk_cancel_appointments(
    data: BulkCancelRequest,
    user: User = Depends(get_current_user),
    svc: AppointmentService = Depends(get_appointment_service),
) -> BulkCancelResponse:
    """Cancela varios turnos de la tienda (1..100 ids distintos). Solo el
    dueno/administrador.

    Cada turno pasa por la cancelacion de la agenda (cobro vivo vencido,
    auditoria, cupo a la lista de espera) y su cliente recibe el aviso por el
    outbox, con ``reason`` como motivo. Lo que no se puede cancelar se saltea
    con su codigo (``APPOINTMENT_ALREADY_CANCELLED``,
    ``APPOINTMENT_ALREADY_STARTED``, ``NOT_FOUND`` si no existe o es de otra
    tienda, ``CONCURRENT_MODIFICATION`` si otra operacion lo tenia tomado);
    lo demas se cancela igual.
    """
    require_roles(
        user,
        STORE_MANAGERS,
        "Solo el dueno o administrador de la tienda puede cancelar turnos en bloque",
    )
    result = await svc.bulk_cancel(
        public_ids=data.appointment_ids, reason=data.reason, actor=user
    )
    return BulkCancelResponse(
        cancelled=result.cancelled,
        skipped=[BulkCancelSkipped(id=id_, code=code) for id_, code in result.skipped],
    )


@router.patch("/{public_id}/release", response_model=AppointmentResponse)
async def release_pending_appointment(
    public_id: PublicIdPath,
    user: User = Depends(get_current_user),
    svc: AppointmentService = Depends(get_appointment_service),
) -> AppointmentResponse:
    """Libera un turno pendiente. Solo el dueno/administrador de la tienda."""
    require_roles(
        user,
        STORE_MANAGERS,
        "Solo el dueno o administrador de la tienda puede liberar un turno",
    )
    appointment = await svc.release_pending(public_id=public_id, actor=user)
    return _to_appointment_response(appointment, user)


@router.patch("/{public_id}/confirm", response_model=AppointmentResponse)
async def confirm_appointment(
    public_id: PublicIdPath,
    user: User = Depends(get_current_user),
    svc: AppointmentService = Depends(get_appointment_service),
) -> AppointmentResponse:
    """Confirma un turno. Solo ADMIN o STAFF."""
    if user.role not in (UserRole.ADMIN, UserRole.STAFF):
        from core.exceptions import PermissionDeniedException

        raise PermissionDeniedException("confirmar turnos")

    appointment = await svc.confirm(public_id=public_id, actor=user)
    return _to_appointment_response(appointment, user)


@router.patch("/{public_id}/complete", response_model=AppointmentResponse)
async def complete_appointment(
    public_id: PublicIdPath,
    user: User = Depends(get_current_user),
    svc: AppointmentService = Depends(get_appointment_service),
) -> AppointmentResponse:
    """Marca un turno como completado. Solo ADMIN o STAFF."""
    if user.role not in (UserRole.ADMIN, UserRole.STAFF):
        from core.exceptions import PermissionDeniedException

        raise PermissionDeniedException("completar turnos")

    appointment = await svc.complete(public_id=public_id, actor=user)
    return _to_appointment_response(appointment, user)


@router.patch("/{public_id}/absent", response_model=AppointmentResponse)
async def mark_absent(
    public_id: PublicIdPath,
    user: User = Depends(get_current_user),
    svc: AppointmentService = Depends(get_appointment_service),
) -> AppointmentResponse:
    """Registra que el cliente no se presentó (AUSENTE). Solo ADMIN o STAFF."""
    if user.role not in (UserRole.ADMIN, UserRole.STAFF):
        from core.exceptions import PermissionDeniedException

        raise PermissionDeniedException("marcar ausencia")

    appointment = await svc.mark_absent(public_id=public_id, actor=user)
    return _to_appointment_response(appointment, user)


@router.patch("/{public_id}/reschedule", response_model=AppointmentResponse)
async def reschedule_appointment(
    public_id: PublicIdPath,
    data: AppointmentReschedule,
    user: User = Depends(get_current_user),
    svc: AppointmentService = Depends(get_appointment_service),
    redis: Redis = Depends(get_redis),
) -> AppointmentResponse:
    """
    Reprograma un turno a una nueva fecha/hora.
    - Cancela el original de forma atómica (con timestamp cancelled_at).
    - Crea uno nuevo con los mismos servicio/staff/cliente.
    - Ambas operaciones quedan registradas en audit_logs.
    - Rol, duenio del turno y jornada del profesional los valida el servicio
      (D-20260929-03/04); ``allow_outside_schedule`` es solo del admin.
    """
    cache_key = _panel_cache_key(
        "panel-reschedule", user.store_id, data.idempotency_key
    )
    request = request_fingerprint(
        "panel-reschedule",
        {
            "appointment": public_id,
            **data.model_dump(mode="json", exclude={"idempotency_key"}),
        },
    )
    cached = await idempotency_guard(cache_key, redis)
    if cached:
        if data.allow_outside_schedule:
            require_roles(
                user,
                STORE_MANAGERS,
                "Solo el dueno o administrador puede mover un turno fuera de horario",
            )
        replayed = await svc.replayed(
            await read_reference(cache_key, cached, redis),
            actor=user,
            request=request,
            idempotency_key=data.idempotency_key,
            starts_at=data.new_starts_at,
        )
        return _to_appointment_response(replayed, user)

    try:
        new_appointment, service, staff = await svc.reschedule(
            public_id=public_id,
            new_starts_at=data.new_starts_at,
            idempotency_key=data.idempotency_key,
            actor=user,
            allow_outside_schedule=data.allow_outside_schedule,
        )
    except Exception:
        await idempotency_release(cache_key, redis)
        raise
    payload = AppointmentResponse(
        public_id=new_appointment.public_id,
        service_id=service.public_id,
        staff_id=staff.public_id,
        starts_at=new_appointment.starts_at,
        ends_at=new_appointment.ends_at,
        status=AppointmentStatus(new_appointment.status),
        notes=new_appointment.notes,
        notes_staff=new_appointment.notes_staff,
        intake_answers=new_appointment.intake_answers or {},
    )
    await _save_reference(cache_key, new_appointment, user, request, redis)
    return _as_seen_by(user, payload)


@router.patch("/{public_id}/notes-staff", response_model=AppointmentResponse)
async def update_staff_notes(
    public_id: PublicIdPath,
    data: AppointmentNotesStaffUpdate,
    user: User = Depends(get_current_user),
    svc: AppointmentService = Depends(get_appointment_service),
) -> AppointmentResponse:
    """Agrega o edita la nota interna del turno (``notes_staff``).

    La edita quien la lee: el admin de la tienda y el profesional asignado al
    turno (403 ``PERMISSION_DENIED`` si no). En cualquier respuesta de turnos,
    el resto del personal recibe ``notes_staff`` en ``null``.
    """
    if user.role not in (UserRole.ADMIN, UserRole.STAFF):
        from core.exceptions import PermissionDeniedException

        raise PermissionDeniedException("editar notas del profesional")

    appointment = await svc.update_staff_notes(
        public_id=public_id, notes_staff=data.notes_staff, actor=user
    )
    return _to_appointment_response(appointment, user)


# ---------------------------------------------------------------------------
# Búsqueda avanzada con filtros dinámicos
# ---------------------------------------------------------------------------


@router.get("/search", response_model=AppointmentSearchResponse)
async def search_appointments(
    client_name: Optional[str] = Query(
        default=None, max_length=100, description="Nombre, apellido o email del cliente"
    ),
    staff_id: Optional[str] = Query(
        default=None,
        max_length=64,
        pattern=PUBLIC_ID_PATTERN,
        description="public_id del profesional",
    ),
    service_id: Optional[str] = Query(
        default=None,
        max_length=64,
        pattern=PUBLIC_ID_PATTERN,
        description="public_id del servicio",
    ),
    statuses: Optional[List[str]] = Query(
        default=None,
        max_length=10,
        description="Estados: pending, confirmed, cancelled, completed",
    ),
    from_date: Optional[LocalDay] = Query(
        default=None, description="Desde (YYYY-MM-DD)"
    ),
    to_date: Optional[LocalDay] = Query(default=None, description="Hasta (YYYY-MM-DD)"),
    # ge Y le (regla 9): sin tope, (page - 1) * page_size desbordaba el entero
    # de la base en el OFFSET y salia 500 (B1-03).
    page: int = Query(default=1, ge=1, le=10_000),
    page_size: int = Query(default=20, ge=1, le=100),
    # F3-06 (aditivo): el total es el mismo en todas las paginas; el panel lo
    # pide en la primera y lo saltea en las demas (``total`` vuelve null).
    include_total: bool = Query(
        default=True, description="false: no cuenta el total (total = null)"
    ),
    # F3-08 (aditivo): `next_cursor` de la pagina anterior; reemplaza a `page`.
    after: Optional[str] = Query(default=None, max_length=CURSOR_MAX_LENGTH),
    pending_deposits: PendingDepositsQuery = False,
    user: User = Depends(get_current_staff),
    db: AsyncSession = Depends(get_db),
) -> AppointmentSearchResponse:
    """
    Búsqueda avanzada de turnos con filtros dinámicos y paginación.
    Todos los parámetros son opcionales y combinables.
    """
    _require_pending_deposits_access(user, pending_deposits)
    filters = AppointmentFilterParams(
        client_name=client_name,
        staff_id=staff_id,
        service_id=service_id,
        statuses=statuses,
        from_date=from_date,
        to_date=to_date,
        page=page,
        page_size=page_size,
        pending_deposits=pending_deposits,
    )

    repo = AppointmentRepository(db)
    total, rows, has_more = await repo.search_appointments(
        filters,
        user.store_id,
        include_total=include_total,
        after=_search_key(after, filters),
    )
    # El telefono del cliente solo lo ve un administrador (dato personal).
    show_phone = has_any_role(user, STORE_MANAGERS)
    show_charge = _can_operate_charges(user)
    results = [
        _to_search_result(
            row, user=user, show_phone=show_phone, show_charge=show_charge
        )
        for row in rows
    ]

    return AppointmentSearchResponse(
        total=total,
        page=filters.page,
        page_size=filters.page_size,
        results=results,
        next_cursor=_next_cursor(rows[-1][0], filters) if has_more else None,
    )


def _require_pending_deposits_access(user: User, pending_deposits: bool) -> None:
    """El modo de senas pendientes es de quien ve el cobro (#405): la recepcion
    sabria quien debe la sena. Va antes de leer el cursor y de consultar."""
    if pending_deposits and not _can_operate_charges(user):
        raise PermissionDeniedException("ver señas pendientes")


def _next_cursor(ultimo: Appointment, filters: AppointmentFilterParams) -> str:
    """Cursor de la ultima fila de la pagina, en el orden del modo pedido."""
    if filters.pending_deposits:
        return encode_asc_cursor(ultimo.expires_at, ultimo.id)
    return encode_cursor(ultimo.starts_at, ultimo.id)


def _search_key(
    after: Optional[str], filters: AppointmentFilterParams
) -> Optional[SearchKey]:
    """Clave del cursor ``after``; 422 si no es uno valido del modo pedido.

    ``after`` y ``page`` > 1 a la vez es ambiguo (dos formas de decir donde
    empieza la pagina) y tambien es 422.
    """
    if after is None:
        return None
    if filters.page != 1:
        raise ValidationException("after y page no se combinan")
    try:
        if filters.pending_deposits:
            return decode_asc_cursor(after)
        return decode_cursor(after)
    except InvalidCursorError:
        raise ValidationException("Cursor de paginacion invalido") from None


def _can_operate_charges(user: User) -> bool:
    """Ve el cobro de cada turno quien opera cobros (2026-10-08): mismo
    criterio que ``payments.router._require_payment_manager``. La recepcion
    busca turnos pero no opera cobros, asi que no ve importes."""
    return user.role in (UserRole.ADMIN, UserRole.STAFF) or user.is_global_admin


def _to_search_result(
    row: AppointmentSearchRow, *, user: User, show_phone: bool, show_charge: bool
) -> AppointmentSearchResult:
    appointment, service, staff_id, staff_name, client, cobro = row
    return AppointmentSearchResult(
        public_id=appointment.public_id,
        starts_at=appointment.starts_at,
        ends_at=appointment.ends_at,
        status=AppointmentStatus(appointment.status),
        notes=appointment.notes,
        notes_staff=internal_notes_for(
            user, staff_id=appointment.staff_id, notes=appointment.notes_staff
        ),
        intake_answers=appointment.intake_answers or {},
        cancelled_at=appointment.cancelled_at,
        completed_at=appointment.completed_at,
        service_name=service.name,
        service_id=service.public_id,
        extra_services=_extra_service_items(appointment.extra_services_snapshot),
        services_label=services_label(
            service.name, appointment.extra_services_snapshot
        ),
        staff_name=staff_name,
        staff_id=staff_id,
        client_name=client.full_name or client.email,
        client_id=client.public_id,
        client_phone=client.phone if show_phone else None,
        client_has_email=is_deliverable_email(appointment.client_email),
        **(_search_charge_fields(appointment, cobro) if show_charge else _SIN_COBRO),
    )


class _SearchChargeFields(TypedDict):
    price_amount: Decimal | None
    payment_status: str | None
    payment_amount: Decimal | None
    remaining_amount: Decimal | None
    remainder_payment: AppointmentRemainderPayment | None
    addons_amount: Decimal | None
    deposit_pending: bool | None
    deposit_channel: DepositChannel | None
    deposit_expires_at: datetime | None


# La recepcion busca turnos pero no opera cobros: no ve importes (2026-10-08).
_SIN_COBRO = _SearchChargeFields(
    price_amount=None,
    payment_status=None,
    payment_amount=None,
    remaining_amount=None,
    remainder_payment=None,
    addons_amount=None,
    deposit_pending=None,
    deposit_channel=None,
    deposit_expires_at=None,
)


def _search_charge_fields(
    appointment: Appointment, cobro: SearchCharge
) -> _SearchChargeFields:
    """Precio, cobro, saldo y resto del turno para quien opera cobros."""
    resto = None
    if cobro.remainder_amount is not None and cobro.remainder_created_at is not None:
        resto = AppointmentRemainderPayment(
            amount=cobro.remainder_amount,
            method=cobro.remainder_method,
            created_at=cobro.remainder_created_at,
        )
    sena = cobro.is_pending_deposit_of(appointment)
    return _SearchChargeFields(
        price_amount=appointment.price_amount,
        payment_status=cobro.payment_status,
        payment_amount=cobro.payment_amount,
        remaining_amount=cobro.remaining_amount,
        remainder_payment=resto,
        addons_amount=appointment.addons_amount,
        deposit_pending=sena,
        deposit_channel=channel_for(cobro.payment_provider) if sena else None,
        deposit_expires_at=appointment.expires_at if sena else None,
    )
