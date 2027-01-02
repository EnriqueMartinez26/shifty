"""
Capa de Servicios de Turnos (AppointmentService).

Responsabilidades:
- Orquestación de la lógica de negocio (crear, cancelar, confirmar, completar).
- Coordinación entre repositorios, auditoría y notificaciones.
- Los repositorios son solo "colecciones de datos"; la inteligencia está aquí.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, TypedDict

import structlog
import ulid

from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from core.availability_cache import AvailabilityCacheClient, invalidate_availability
from core.database import _apply_tenant_context
from core.db_errors import is_concurrency_conflict
from core.panel_phone import panel_phone_key
from core.roles import STORE_MANAGERS, require_roles
from core.utils import ensure_utc_aware, now_utc
from core.uow import AbstractUnitOfWork
from core.idempotency import OperationReference
from core.exceptions import (
    AppException,
    AppointmentConflictException,
    AppointmentNotFoundException,
    BlockedScheduleException,
    ResourceNotFoundException,
    ValidationException,
)
from http import HTTPStatus

from infrastructure.persistence.models.appointment import BOOKED_VIA_PANEL
from modules.appointments.domain_service import SchedulingDomainService
from modules.appointments.guards import (
    reject_already_cancelled,
    reject_already_started,
    reject_confirm_with_pending_deposit,
    reject_inactive,
    reject_reschedule_with_pending_deposit,
    reject_reschedule_with_remainder,
    require_can_edit_internal_notes,
    require_can_manage_appointment,
)
from modules.appointments.working_hours import staff_ids_working_range
from modules.appointments.model import Appointment, AppointmentStatus
from modules.audit.model import AuditAction
from modules.auth.service import normalize_email
from modules.appointment_blocks.service import EVENT_CANCELLED_BY_BLOCK
from modules.appointments.replay import require_same_operation
from modules.appointments.repository import RecentPortalRow
from modules.appointments.schemas import RECENT_PORTAL_LIMIT
from modules.notifications.tasks import (
    EVENT_APPOINTMENT_BOOKED_BY_PANEL,
    EVENT_APPOINTMENT_COMPLETED,
    EVENT_APPOINTMENT_CONFIRMED,
    EVENT_APPOINTMENT_RESCHEDULED,
    build_client_details,
    is_deliverable_email,
)
from modules.payments.model import JsonValue, Payment, PaymentStatus
from modules.payments.service import expire_live_charge
from modules.public_api.repository import PublicRepository, RangeRejection
from modules.services.model import Service
from modules.services.selection import rescheduled_duration
from modules.staff.model import Staff, StaffBlock
from modules.stores.model import Store
from modules.users.model import User
from modules.users.repository import client_phone_text
from modules.waitlist.events import EVENT_SLOT_RELEASED, slot_released_payload

if TYPE_CHECKING:
    pass

logger = structlog.get_logger()


class AppointmentBookPayload(TypedDict, total=False):
    service_id: str
    staff_id: str
    starts_at: datetime
    notes: str | None
    intake_answers: dict[str, str]
    idempotency_key: str


class ClientBookingPayload(TypedDict, total=False):
    """Alta del panel para un cliente (FF-04); ver ``AppointmentCreate``."""

    service_id: str
    staff_id: str | None
    starts_at: datetime
    notes: str | None
    idempotency_key: str
    client_name: str
    client_phone: str
    client_email: str | None
    client_id: str | None
    allow_outside_schedule: bool


@dataclass
class BulkCancelResult:
    """Lo que hizo una cancelacion en bloque: ids cancelados y salteados."""

    cancelled: list[str] = field(default_factory=list)
    # ``(id, codigo)``: el ``error_code`` de la cancelacion de a uno.
    skipped: list[tuple[str, str]] = field(default_factory=list)


class ReminderScheduleService:
    """Owns the reminder marker and outbox transaction for one schedule attempt."""

    def __init__(self, uow: AbstractUnitOfWork) -> None:
        self.uow = uow

    async def schedule_reminder(
        self,
        *,
        appointment_id: str,
        column: str,
        scheduled_at: datetime,
        payload: dict[str, Any],
    ) -> bool:
        """Commit one marker+outbox attempt, including a no-op, then close it.

        A plain ``AsyncSession`` commit returns the connection to the pool;
        ``TenantSession.commit()`` reapplies RLS context and opens a new
        transaction, which must not stay alive across reminder dispatch work.
        SMTP is handled later by the regular outbox worker.
        """
        try:
            scheduled = await self.uow.appointments.schedule_reminder(
                appointment_id,
                column,
                scheduled_at,
                payload,
            )
            await AsyncSession.commit(self.uow.session)
        except BaseException:
            await AsyncSession.rollback(self.uow.session)
            raise
        return scheduled


class AppointmentService:
    """
    Servicio principal de turnos.
    Se instancia por request, inyectando db y redis desde FastAPI Depends.
    """

    def __init__(self, uow: AbstractUnitOfWork, cache: AvailabilityCacheClient) -> None:
        self.uow = uow
        self.cache = cache
        self.scheduler = SchedulingDomainService()

    # ------------------------------------------------------------------
    # Crear turno
    # ------------------------------------------------------------------

    async def book(
        self,
        *,
        data: AppointmentBookPayload,
        store_id: str,
        actor: User,
    ) -> tuple[Appointment, Service, Staff]:
        """
        Crea un nuevo turno con:
          1. Resolución de servicio y staff.
          2. Bloqueo pesimista (FOR UPDATE) antes de leer bloqueos y conflictos.
          3. Validación de agenda (con sugerencia de horario si choca).
          4. Inserción atómica + registro de auditoría + aviso en el outbox.
          5. Invalidación, fuera de la transacción.

        `actor` NO esta sujeto a min_booking_notice_hours (regla del cliente
        publico); el "no agendar en el pasado" lo garantiza AppointmentCreate.
        Reserva al propio actor como cliente: ver ``_self_booking``.
        """
        # 1. Resolver entidades acotadas a la tienda del turno: sin esto, un
        # admin podia mandar el id de un servicio o de un profesional de OTRA
        # tienda y el turno se creaba igual, apareciendo en la agenda ajena.
        service = await self.uow.appointments.get_service_by_public_id(
            data["service_id"], store_id
        )
        if not service:
            raise ResourceNotFoundException("Servicio", data["service_id"])

        staff = await self.uow.appointments.get_staff_by_public_id(
            data["staff_id"], store_id
        )
        if not staff:
            raise ResourceNotFoundException("Profesional", data["staff_id"])

        starts_at: datetime = data["starts_at"]
        ends_at: datetime = starts_at + timedelta(minutes=service.duration_minutes)

        # 2 y 3. Lock del profesional antes de leer bloqueos y conflictos.
        await self._lock_and_validate_slot(
            store_id=store_id,
            staff_id=staff.id,
            starts_at=starts_at,
            ends_at=ends_at,
            duration_minutes=service.duration_minutes,
        )

        # 4. Creación atómica con auditoría
        appointment = _self_booking(data, store_id, service, staff, actor, ends_at)
        self.uow.appointments.add(appointment)
        await self.uow.audit.log(
            action=AuditAction.CREATE,
            resource_type="Appointment",
            resource_id=appointment.public_id,
            store_id=appointment.store_id,
            actor=actor,
            payload_after={
                "status": appointment.status,
                "starts_at": starts_at.isoformat(),
                "ends_at": ends_at.isoformat(),
                "service_id": service.public_id,
                "staff_id": staff.public_id,
            },
        )
        # El mail al cliente lo manda el lote del outbox (F2-02).
        self._publish_client_mail(appointment, EVENT_APPOINTMENT_BOOKED_BY_PANEL)
        await self._commit_before_network()
        try:
            # 5. El cupo ya no esta libre: la disponibilidad lo refleja ya.
            await invalidate_availability(self.cache, store_id, starts_at)
        finally:
            await _apply_tenant_context(self.uow.session)
        return appointment, service, staff

    async def book_for_client(
        self,
        *,
        data: ClientBookingPayload,
        store_id: str,
        actor: User,
    ) -> tuple[Appointment, Service, Staff]:
        """Turno del panel PARA UN CLIENTE de la tienda (FF-04, 2026-09-24).

        El dueno, la recepcion o el profesional cargan a alguien que llama o
        esta en el local. Decisiones del dueno (delegadas): sin antelacion
        minima y con inicio posible en el pasado (la tienda carga un walk-in
        despues, decision del 2026-09-25; el schema solo pone las cotas de
        +-2 anios contra el desborde), sin OTP ni campos extra, sin sena:
        nace CONFIRMED y sin cobro (el link
        de pago se genera despues, si hace falta, por el endpoint de siempre).
        Horario del profesional salvo ``allow_outside_schedule`` (el router lo
        reserva al admin); bloqueos, choques y buffer siempre.

        Identidad: el telefono SI adopta la ficha del cliente de ESTA tienda:
        quien carga es personal autenticado de la tienda, no un anonimo
        ("un telefono sin OTP no es de nadie" es la regla del portal). La
        ficha existente no se pisa. Cual es la ficha: ``_panel_client``.

        Mismo camino de concurrencia que el portal (regla 4): lock del
        profesional, relectura de bloqueo y choque bajo el lock, INSERT; la
        exclusion GiST es la ultima defensa. Aviso al cliente por el outbox en
        la misma transaccion (F2-02), invalidacion despues del commit plano.
        """
        service = await self.uow.appointments.get_service_by_public_id(
            data["service_id"], store_id
        )
        if not service or not service.is_active:
            raise ResourceNotFoundException("Servicio", data["service_id"])
        starts_at = ensure_utc_aware(data["starts_at"])
        ends_at = starts_at + timedelta(minutes=service.duration_minutes)
        outside_schedule = bool(data.get("allow_outside_schedule", False))

        repo = PublicRepository(self.uow.session)
        candidates = _requested_staff(
            await repo.qualified_staff(store_id, service), data.get("staff_id")
        )
        client = await self._panel_client(repo, store_id, data)
        staff = await self._lock_panel_staff(
            repo,
            store_id,
            candidates,
            starts_at,
            ends_at,
            chosen=bool(data.get("staff_id")),
            require_schedule=not outside_schedule,
        )

        appointment = _client_booking(
            data, store_id, service, staff, client, starts_at, ends_at
        )
        self.uow.appointments.add(appointment)
        await self.uow.audit.log(
            action=AuditAction.CREATE,
            resource_type="Appointment",
            resource_id=appointment.public_id,
            store_id=store_id,
            actor=actor,
            payload_after=_client_booking_audit(
                appointment, service, staff, outside_schedule=outside_schedule
            ),
        )
        # Un email tecnico (.noreply) o ninguno: no hay a quien avisar. Y un
        # turno que ya empezo (la tienda carga un walk-in despues) no lleva
        # "turno confirmado": el cliente ya estuvo.
        if is_deliverable_email(appointment.client_email) and starts_at >= now_utc():
            self._publish_client_mail(appointment, EVENT_APPOINTMENT_BOOKED_BY_PANEL)
        await self._commit_before_network()
        try:
            await invalidate_availability(self.cache, store_id, starts_at)
        finally:
            await _apply_tenant_context(self.uow.session)
        return appointment, service, staff

    async def _panel_client(
        self, repo: PublicRepository, store_id: str, data: ClientBookingPayload
    ) -> User:
        """La ficha del turno: la elegida; si no, la unica con ese telefono; si
        no hay, una nueva.

        Que telefonos son el mismo lo dice ``core.panel_phone``. Con dos fichas
        posibles no se elige por nadie, tampoco la de digitos exactos. La
        elegida tiene que ser de ese telefono: si no, el turno quedaria a
        nombre de una persona con el numero de otra.
        """
        phone = data["client_phone"]
        client_id = data.get("client_id")
        if client_id:
            chosen = await repo.get_client_by_id(store_id, client_id)
            if chosen is None:
                raise ResourceNotFoundException("Cliente", client_id)
            stored = client_phone_text(chosen.phone or "")
            if panel_phone_key(stored) != panel_phone_key(phone):
                raise AppException(
                    message=(
                        "El teléfono no es el del cliente elegido. "
                        "Volvé a buscarlo y elegilo de nuevo."
                    ),
                    http_status=HTTPStatus.CONFLICT,
                    error_code="CLIENT_PHONE_MISMATCH",
                )
            return chosen
        matches = await repo.clients_with_phone_digits(store_id, phone)
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise AppException(
                message=(
                    "Hay más de una ficha con ese teléfono. Un administrador "
                    "tiene que elegir el cliente o corregirlo en Usuarios."
                ),
                http_status=HTTPStatus.CONFLICT,
                error_code="CLIENT_PHONE_AMBIGUOUS",
            )
        return await repo.create_client(
            store_id=store_id,
            phone=phone,
            name=data["client_name"],
            email=data.get("client_email"),
        )

    async def _lock_panel_staff(
        self,
        repo: PublicRepository,
        store_id: str,
        candidates: list[Staff],
        starts_at: datetime,
        ends_at: datetime,
        *,
        chosen: bool,
        require_schedule: bool,
    ) -> Staff:
        """El profesional del turno, ya lockeado y con la agenda releida bajo
        el lock (regla 4). Elegido: su motivo exacto de rechazo; "cualquiera":
        el primero libre en el orden de desempate del portal."""
        buffer_minutes = await self.uow.appointments.get_store_buffer_minutes(store_id)
        if chosen:
            staff = candidates[0]
            _raise_for_rejection(
                await repo.staff_can_take_range(
                    staff.id,
                    starts_at,
                    ends_at,
                    store_id=store_id,
                    buffer_minutes=buffer_minutes,
                    require_schedule=require_schedule,
                )
            )
            return staff
        picked = await repo.pick_staff_for_range(
            store_id,
            candidates,
            starts_at,
            ends_at,
            buffer_minutes=buffer_minutes,
            require_schedule=require_schedule,
        )
        if picked is None:
            raise AppException(
                message="No hay profesionales disponibles para ese horario",
                http_status=HTTPStatus.CONFLICT,
                error_code="NO_STAFF_AVAILABLE",
            )
        return picked

    async def _commit_before_network(self) -> None:
        """Commit PLANO antes de salir a la red (Redis) (F1-05, R8-05).

        El commit de ``TenantSession`` reaplica el contexto y con eso abre
        otra transaccion en el acto: la llamada de red corria con la conexion
        ``idle in transaction``. Patron de AUD2-B2-08: commit de
        ``AsyncSession`` (la conexion vuelve al pool), invalidacion, y recien
        despues ``_apply_tenant_context``. Desde F2-02 el mail ya no sale del
        request: va por el outbox.
        """
        await AsyncSession.commit(self.uow.session)

    async def _commit_and_invalidate(self, store_id: str, *instants: datetime) -> None:
        """Commit plano, invalidacion de la disponibilidad y contexto de tienda.

        Sale de ``reschedule`` (B1-12, regla 29): la invalidacion es la llamada
        de red, va despues del commit y el contexto se reaplica siempre, aun si
        la invalidacion levanta (``_commit_before_network``).
        """
        await self._commit_before_network()
        try:
            await invalidate_availability(self.cache, store_id, *instants)
        finally:
            await _apply_tenant_context(self.uow.session)

    def _publish_client_mail(self, appointment: Appointment, event_type: str) -> None:
        """Aviso al cliente por el outbox, en la transaccion del cambio (F2-02).

        Antes el request mandaba SMTP despues del commit (hasta 10 s por
        operacion). El lote del outbox relee el turno y manda tras su commit;
        si este commit no ocurre, el aviso tampoco existe.
        """
        self.uow.outbox.publish(
            store_id=appointment.store_id,
            event_type=event_type,
            payload={"appointment_id": appointment.id},
        )

    async def _lock_and_validate_slot(
        self,
        *,
        store_id: str,
        staff_id: str,
        starts_at: datetime,
        ends_at: datetime,
        duration_minutes: int,
        exclude_appointment_id: str | None = None,
    ) -> None:
        """Lock del profesional, relectura de bloqueo y choque, y validacion.

        Regla 4: el ``FOR UPDATE`` va ANTES de leer bloqueos y conflictos. Antes
        los bloqueos se leian sin el lock: un bloqueo creado entre esa lectura
        y el INSERT dejaba un turno adentro (2026-09-10; en la reprogramacion,
        B1-05). Lo comparten ``book`` y ``reschedule``.
        """
        buffer_minutes = await self.uow.appointments.get_store_buffer_minutes(store_id)
        block, conflict = await self.uow.appointments.lock_and_read_range(
            staff_id,
            starts_at,
            ends_at,
            buffer_minutes=buffer_minutes,
            exclude_appointment_id=exclude_appointment_id,
        )
        await self._validate_or_suggest(
            store_id=store_id,
            staff_id=staff_id,
            requested_start=starts_at,
            requested_end=ends_at,
            conflict=conflict,
            block=block,
            duration_minutes=duration_minutes,
            buffer_minutes=buffer_minutes,
        )

    # ------------------------------------------------------------------
    # Cambios de estado
    # ------------------------------------------------------------------

    async def cancel(self, *, public_id: str, actor: User) -> Appointment:
        """Cancela un turno verificando la transición de estado.

        Decision de Mateo (2026-09-25, D2): el personal que puede cancelar
        (admin, recepcion, profesional) cancela tambien un turno con cobro
        vivo, sin depender de la liberacion del admin. La cancelacion hace lo
        mismo que ``release_pending`` con el cobro, en ESTA transaccion: lo
        vence por la entidad y publica ``payment.preference.expire`` (el link
        de MP lo vence el outbox despues, sin lock: regla 5). Orden de locks
        turno -> pago (regla 7). Un pago ya acreditado no se toca: el turno se
        cancela como siempre y la devolucion la decide la tienda.

        Quien y cuando (2026-09-29): el admin y la recepcion cancelan
        cualquier turno de la tienda y el profesional solo los suyos
        (D-20260929-03, 403 ``PERMISSION_DENIED``); un turno que ya empezo no
        se cancela, se completa o se marca ausente (D-20260929-05, 409
        ``APPOINTMENT_ALREADY_STARTED``).
        """
        appointment = await self._cancel_locked(
            public_id=public_id, actor=actor, charge_reason="staff_cancel"
        )
        await self.uow.commit()

        await invalidate_availability(
            self.cache, appointment.store_id, appointment.starts_at
        )

        return appointment

    async def bulk_cancel(
        self, *, public_ids: list[str], reason: str | None, actor: User
    ) -> BulkCancelResult:
        """Cancela varios turnos de la tienda (S6, paquete antiabuso, 2026-10-22).

        Cada turno pasa por el MISMO nucleo que ``cancel`` (``_cancel_locked``:
        lock del turno, guardas, transicion por la entidad, vencimiento del
        cobro vivo con orden turno -> pago, auditoria y cupo liberado a la
        lista de espera) y ademas deja el aviso al cliente en el outbox, en
        su transaccion. Solo administradores (lo exige el router).

        Una transaccion por turno, con su commit (el de ``cancel``): un turno
        que no se puede cancelar no deshace los demas. Cada turno corre en su
        savepoint: lo que no se cancela vuelve atras (lock incluido) y se
        saltea con el ``error_code`` de la cancelacion de a uno (``NOT_FOUND``
        si no existe o es de otra tienda). Un turno que pierde una carrera con
        otra transaccion (deadlock, serializacion, ``lock_timeout`` o la
        columna ``version``: ``core/db_errors.is_concurrency_conflict``) se
        saltea con ``CONCURRENT_MODIFICATION``, el codigo del 409 de
        ``main.py``, y el resto sigue: sin esto, uno solo devolvia 500 con los
        anteriores ya cancelados. Cualquier otro error sube como 500. Los ids
        se recorren ordenados: con un orden total dos limpiezas a la vez sobre
        los mismos turnos no se cruzan en deadlock. La disponibilidad se
        invalida una vez al final, con todos los horarios liberados (cada dia
        se toca una sola vez).
        """
        store_id = actor.store_id
        store = await self.uow.appointments.get_store_by_id(store_id)
        result = BulkCancelResult()
        liberados: list[datetime] = []
        for public_id in sorted(set(public_ids)):
            try:
                async with self.uow.session.begin_nested():
                    appointment = await self._cancel_locked(
                        public_id=public_id,
                        actor=actor,
                        charge_reason="bulk_cancel",
                        audit_extra={"reason": "bulk_cancel", "cancel_reason": reason},
                    )
                    self._publish_cancellation_mail(appointment, store, reason)
            except AppointmentNotFoundException:
                result.skipped.append((public_id, "NOT_FOUND"))
                continue
            except AppException as exc:
                result.skipped.append((public_id, exc.error_code))
                continue
            except (DBAPIError, StaleDataError) as exc:
                if not is_concurrency_conflict(exc):
                    raise
                logger.warning(
                    "bulk_cancel_concurrency_conflict",
                    store_id=store_id,
                    appointment_id=public_id,
                    error_type=type(exc).__name__,
                )
                result.skipped.append((public_id, "CONCURRENT_MODIFICATION"))
                continue
            await self.uow.commit()
            result.cancelled.append(appointment.public_id)
            liberados.append(appointment.starts_at)
        if liberados:
            await invalidate_availability(self.cache, store_id, *liberados)
        return result

    async def _cancel_locked(
        self,
        *,
        public_id: str,
        actor: User,
        charge_reason: str,
        audit_extra: dict[str, JsonValue] | None = None,
    ) -> Appointment:
        """Nucleo de la cancelacion del panel, SIN commit (lo hace el llamador).

        Toda guarda levanta antes de escribir: un rechazo no deja cambios
        pendientes en la sesion (solo el lock de la fila).
        """
        # Lock pesimista antes de leer: sin esto, dos transiciones validas
        # y distintas pueden partir del mismo estado origen (TOCTOU).
        await self.uow.appointments.lock_by_public_id(public_id, actor.store_id)
        appointment = await self.uow.appointments.get_by_public_id(
            public_id, actor.store_id
        )
        if not appointment:
            raise AppointmentNotFoundException(public_id)
        # Rol y duenio del turno (D-20260929-03), bajo el lock.
        require_can_manage_appointment(appointment, actor, "cancelar este turno")
        # Ya cancelado: 409, bajo el lock (dos a la vez no pasan las dos).
        reject_already_cancelled(appointment)
        # Ya empezo: se completa o se marca ausente (D-20260929-05).
        reject_already_started(appointment)

        payload_before = {"status": appointment.status}

        # El modelo valida internamente la transición (lanza excepción si
        # inválida) ANTES de tocar el cobro: un turno terminal no vence nada.
        appointment.apply_status_transition(AppointmentStatus.CANCELLED)
        payload_after: dict[str, JsonValue] = {
            "status": appointment.status,
            **(audit_extra or {}),
        }
        payment = await self.uow.payments.get_by_appointment_locked(
            appointment.id, actor.store_id
        )
        vencido = expire_live_charge(
            self.uow.session,
            payment,
            reason=charge_reason,
            released_by=actor.public_id,
        )
        if vencido is not None:
            payload_after["expired_payment_id"] = vencido.id

        await self.uow.audit.log(
            action=AuditAction.STATUS_CHANGE,
            resource_type="Appointment",
            resource_id=appointment.public_id,
            store_id=appointment.store_id,
            actor=actor,
            payload_before=payload_before,
            payload_after=payload_after,
        )
        self._publish_slot_released(appointment, reason="cancelled")
        return appointment

    def _publish_cancellation_mail(
        self, appointment: Appointment, store: Store | None, reason: str | None
    ) -> None:
        """Aviso "turno cancelado por la tienda" al cliente, por el outbox.

        Reusa el evento y la plantilla de la cancelacion por bloqueo
        (``appointment.cancelled_by_block`` -> mail ``cancellation``): el lote
        del outbox lo despacha despues de su commit (ningun mail dentro de una
        transaccion). Sin email entregable no hay aviso. ``client_reason`` es
        el "Motivo" que ve el cliente: aca ``reason`` se escribe para el; el
        de un bloqueo es interno y no se publica (#407).
        """
        if not is_deliverable_email(appointment.client_email):
            return
        details = build_client_details(
            appointment, appointment.service, appointment.staff, store
        )
        details["client_email"] = appointment.client_email
        details["client_reason"] = reason or ""
        self.uow.outbox.publish(
            store_id=appointment.store_id,
            event_type=EVENT_CANCELLED_BY_BLOCK,
            payload=details,
        )

    async def recent_portal(
        self, *, actor: User, hours: int
    ) -> tuple[list[RecentPortalRow], bool]:
        """Turnos futuros activos del portal de las ultimas ``hours`` horas.

        Devuelve hasta ``RECENT_PORTAL_LIMIT`` filas y si habia mas.
        """
        now = now_utc()
        filas = await self.uow.appointments.list_recent_portal(
            actor.store_id,
            created_since=now - timedelta(hours=hours),
            now=now,
            limit=RECENT_PORTAL_LIMIT + 1,
        )
        return filas[:RECENT_PORTAL_LIMIT], len(filas) > RECENT_PORTAL_LIMIT

    async def confirm(self, *, public_id: str, actor: User) -> Appointment:
        """Confirma un turno (solo ADMIN o STAFF).

        Un turno que espera su sena con el cobro vivo no se confirma aca: 409
        ``DEPOSIT_PENDING_CONFIRM_DENIED`` (``reject_confirm_with_pending_deposit``,
        revision 4R de la PR #108). Se confirma registrando el pago en Cobros,
        para que ningun turno confirmado quede con un cobro vivo.
        """
        # Lock pesimista antes de leer: sin esto, dos transiciones validas
        # y distintas pueden partir del mismo estado origen (TOCTOU).
        await self.uow.appointments.lock_by_public_id(public_id, actor.store_id)
        appointment = await self.uow.appointments.get_by_public_id(
            public_id, actor.store_id
        )
        if not appointment:
            raise AppointmentNotFoundException(public_id)
        if appointment.status == AppointmentStatus.PENDING_PAYMENT.value:
            # Orden turno -> pago (regla 7): el turno ya esta lockeado.
            payment = await self.uow.payments.get_by_appointment_locked(
                appointment.id, actor.store_id
            )
            reject_confirm_with_pending_deposit(
                appointment, live_payment=payment is not None and payment.is_live_charge
            )

        payload_before = {"status": appointment.status}
        appointment.apply_status_transition(AppointmentStatus.CONFIRMED)

        await self.uow.audit.log(
            action=AuditAction.STATUS_CHANGE,
            resource_type="Appointment",
            resource_id=appointment.public_id,
            store_id=appointment.store_id,
            actor=actor,
            payload_before=payload_before,
            payload_after={"status": appointment.status},
        )

        # Mail "turno confirmado": por el outbox (F2-02), best-effort; un SMTP
        # caido no deshace la confirmacion.
        self._publish_client_mail(appointment, EVENT_APPOINTMENT_CONFIRMED)
        await self.uow.commit()
        return appointment

    def _publish_slot_released(self, appointment: Appointment, *, reason: str) -> None:
        """Lista de espera: el cupo vuelve a estar libre (misma transaccion)."""
        self.uow.outbox.publish(
            store_id=appointment.store_id,
            event_type=EVENT_SLOT_RELEASED,
            payload=slot_released_payload(
                staff_id=appointment.staff_id,
                service_id=appointment.service_id,
                appointment_id=appointment.id,
                starts_at=appointment.starts_at,
                ends_at=appointment.ends_at,
                reason=reason,
            ),
        )

    async def complete(self, *, public_id: str, actor: User) -> Appointment:
        """Marca un turno como completado."""
        # Lock pesimista antes de leer: sin esto, dos transiciones validas
        # y distintas pueden partir del mismo estado origen (TOCTOU).
        await self.uow.appointments.lock_by_public_id(public_id, actor.store_id)
        appointment = await self.uow.appointments.get_by_public_id(
            public_id, actor.store_id
        )
        if not appointment:
            raise AppointmentNotFoundException(public_id)

        payload_before = {"status": appointment.status}
        appointment.apply_status_transition(AppointmentStatus.COMPLETED)

        await self.uow.audit.log(
            action=AuditAction.STATUS_CHANGE,
            resource_type="Appointment",
            resource_id=appointment.public_id,
            store_id=appointment.store_id,
            actor=actor,
            payload_before=payload_before,
            payload_after={
                "status": appointment.status,
                "completed_at": appointment.completed_at.isoformat()
                if appointment.completed_at
                else None,
            },
        )

        # Mail "reserva tu proximo turno": por el outbox (F2-02), que respeta
        # el interruptor de mails automaticos de la tienda.
        self._publish_client_mail(appointment, EVENT_APPOINTMENT_COMPLETED)
        await self.uow.commit()
        return appointment

    async def mark_absent(self, *, public_id: str, actor: User) -> Appointment:
        """
        Marca el turno como AUSENTE (cliente no se presentó).
        Solo aplicable desde CONFIRMED.
        """
        # Lock pesimista antes de leer: sin esto, dos transiciones validas
        # y distintas pueden partir del mismo estado origen (TOCTOU).
        await self.uow.appointments.lock_by_public_id(public_id, actor.store_id)
        appointment = await self.uow.appointments.get_by_public_id(
            public_id, actor.store_id
        )
        if not appointment:
            raise AppointmentNotFoundException(public_id)

        payload_before = {"status": appointment.status}
        appointment.apply_status_transition(AppointmentStatus.ABSENT)

        await self.uow.audit.log(
            action=AuditAction.STATUS_CHANGE,
            resource_type="Appointment",
            resource_id=appointment.public_id,
            store_id=appointment.store_id,
            actor=actor,
            payload_before=payload_before,
            payload_after={"status": appointment.status},
        )

        await self.uow.commit()
        return appointment

    async def release_pending(self, *, public_id: str, actor: User) -> Appointment:
        """Libera un turno pendiente y vence su pago en curso.

        Cruza dos agregados (turno + pago); por eso es un caso de uso de
        servicio y no del router. Un turno con pago ya acreditado no se libera:
        primero hay que reembolsar.

        El link de Mercado Pago NO se vence aca (B1-04, regla 5): antes el PUT
        a MP corria con el turno y el pago bajo ``FOR UPDATE`` y, con MP caido,
        el turno no se liberaba (502 ``PAYMENT_PREFERENCE_EXPIRATION_FAILED``).
        Ahora se publica ``payment.preference.expire`` en la misma transaccion
        y el outbox lo vence despues, sin lock, con reintento.
        """
        appointment = await self._lock_releasable(public_id, actor)
        payment = await self._expire_pending_payment(appointment, actor)

        previous_status = appointment.status
        appointment.apply_status_transition(AppointmentStatus.EXPIRED)
        await self.uow.audit.log(
            action=AuditAction.STATUS_CHANGE,
            resource_type="Appointment",
            resource_id=appointment.public_id,
            store_id=appointment.store_id,
            actor=actor,
            payload_before={"status": previous_status},
            payload_after={
                "status": appointment.status,
                "reason": "manual_store_release",
            },
        )
        self.uow.outbox.publish(
            store_id=actor.store_id,
            event_type="appointment.released",
            payload={
                "appointment_id": appointment.id,
                "payment_id": payment.id if payment else None,
                "released_by": actor.public_id,
            },
        )
        self._publish_slot_released(appointment, reason="released")
        await self.uow.commit()

        await invalidate_availability(
            self.cache, appointment.store_id, appointment.starts_at
        )
        return appointment

    async def _lock_releasable(self, public_id: str, actor: User) -> Appointment:
        await self.uow.appointments.lock_by_public_id(public_id, actor.store_id)
        appointment = await self.uow.appointments.get_by_public_id(
            public_id, actor.store_id
        )
        if not appointment:
            raise AppointmentNotFoundException(public_id)
        if appointment.status not in {
            AppointmentStatus.PENDING.value,
            AppointmentStatus.PENDING_PAYMENT.value,
        }:
            raise AppException(
                message="Solo se pueden liberar turnos pendientes",
                http_status=HTTPStatus.CONFLICT,
                error_code="APPOINTMENT_NOT_RELEASABLE",
            )
        return appointment

    async def _expire_pending_payment(
        self, appointment: Appointment, actor: User
    ) -> Payment | None:
        """Vence el cobro pendiente bajo lock; el link de MP va por el outbox."""
        payment = await self.uow.payments.get_by_appointment_locked(
            appointment.id, actor.store_id
        )
        if payment and (
            payment.is_accredited or payment.status == PaymentStatus.REFUNDED.value
        ):
            raise AppException(
                message="No se puede liberar un turno que ya tiene un pago acreditado",
                http_status=HTTPStatus.CONFLICT,
                error_code="PAID_APPOINTMENT_NOT_RELEASABLE",
            )
        expire_live_charge(
            self.uow.session,
            payment,
            reason="manual_store_release",
            released_by=actor.public_id,
        )
        return payment

    async def update_staff_notes(
        self, *, public_id: str, notes_staff: str, actor: User
    ) -> Appointment:
        """
        Actualiza las notas del profesional sobre el turno.
        Solo el ADMIN o el profesional del turno (#408).
        """
        appointment = await self.uow.appointments.get_by_public_id(
            public_id, actor.store_id
        )
        if not appointment:
            raise AppointmentNotFoundException(public_id)
        require_can_edit_internal_notes(appointment, actor)

        # La auditoria registra el hecho (quien, cuando, largo), nunca el
        # texto: las notas pueden ser clinicas y audit_logs no se purga
        # (L3-02, 2026-09-25). La migracion c7e9a1b3d5f7 recorto las viejas.
        payload_before = staff_notes_audit_payload(appointment.notes_staff)
        appointment.notes_staff = notes_staff

        await self.uow.audit.log(
            action=AuditAction.UPDATE,
            resource_type="Appointment",
            resource_id=appointment.public_id,
            store_id=appointment.store_id,
            actor=actor,
            payload_before=payload_before,
            payload_after=staff_notes_audit_payload(notes_staff),
        )

        await self.uow.commit()
        return appointment

    async def reschedule(
        self,
        *,
        public_id: str,
        new_starts_at: datetime,
        idempotency_key: str,
        actor: User,
        allow_outside_schedule: bool = False,
    ) -> tuple[Appointment, Service, Staff]:
        """
        Reprograma un turno: cancela el original y crea uno nuevo.

        Quien y a donde (2026-09-29): rol y duenio del turno como al cancelar
        (D-20260929-03) y el horario nuevo dentro de la jornada EFECTIVA del
        profesional (la suya o, sin franjas, la del local: D-20260929-01/02),
        salvo ``allow_outside_schedule``, que es solo del admin y explicito
        (D-20260929-04; 403 para el resto, 409 ``OUT_OF_SCHEDULE`` sin el).

        Implementación:
          1. Lock y lectura del turno original y, despues, de su cobro
             (orden turno -> pago, regla 7).
          2. Lock del profesional y validación de la nueva fecha/hora.
          3. Vencer el cobro vivo del original, cancelarlo y crear el nuevo,
             con auditoría.
          4. Todo en una única transacción atómica, con el aviso en el outbox;
             invalidación después.

        Cobro vivo (decision de Mateo 2026-09-25, misma regla que D2 para
        cancelar): el link del panel de un turno confirmado se vence en esta
        transaccion con ``expire_live_charge`` (el link de MP lo vence el
        outbox, sin lock) en vez de dejarlo apuntando a un turno cancelado; el
        turno nuevo nace sin cobro. Un ``pending_payment`` (sena REQUERIDA
        pendiente) no se reprograma: 409 ``DEPOSIT_PENDING_RESCHEDULE_DENIED``
        bajo el lock del turno y antes de tocar nada (decision de Mateo
        2026-09-25: opcion A).

        El dueno reprograma sin la antelacion minima; el "no pasado" lo valida
        el schema AppointmentReschedule.
        """
        if allow_outside_schedule:
            require_roles(
                actor,
                STORE_MANAGERS,
                "Solo el dueno o administrador puede mover un turno fuera de horario",
            )
        original, payment = await self._lock_reschedulable(public_id, actor)
        service, staff = await self._service_and_staff_of(original, actor)

        # Conserva los servicios extra (decision de Mateo, 2026-10-16).
        duration = rescheduled_duration(service, original)
        ends_at = new_starts_at + timedelta(minutes=duration)
        if not allow_outside_schedule:
            await self._require_working_hours(
                original.store_id, original.staff_id, new_starts_at, ends_at
            )
        await self._lock_and_validate_slot(
            store_id=original.store_id,
            staff_id=original.staff_id,
            starts_at=new_starts_at,
            ends_at=ends_at,
            duration_minutes=duration,
            exclude_appointment_id=original.id,
        )

        new_appointment = await self._swap_for_new_slot(
            original, payment, service, new_starts_at, ends_at, idempotency_key, actor
        )
        # El cliente tiene que enterarse del horario nuevo: la fila nueva nace
        # despues de starts_at-24h, asi que el recordatorio de 24 horas ya no
        # le corresponde y sin este mail no se enteraba por ningun canal. Va
        # por el outbox, en esta transaccion (F2-02).
        # Un horario que ya paso (la tienda corrige un walk-in, decision del
        # dueno 2026-09-25) no lleva "tu turno cambio": el cliente ya estuvo.
        if ensure_utc_aware(new_starts_at) >= now_utc():
            self._publish_client_mail(new_appointment, EVENT_APPOINTMENT_RESCHEDULED)
        await self._commit_and_invalidate(
            original.store_id, original.starts_at, new_starts_at
        )
        return new_appointment, service, staff

    async def replayed(
        self,
        reference: OperationReference,
        *,
        actor: User,
        request: str,
        idempotency_key: str,
        starts_at: datetime,
        own_booking: bool = False,
    ) -> Appointment:
        """El turno de una operacion ya hecha, releido para repetir su respuesta.

        No escribe nada. Exige el permiso de HOY sobre el turno (#415): antes
        la respuesta guardada salia sin volver a mirarlo. ``own_booking``: el
        auto-turno tambien lo repite quien figura como cliente, aunque sea en
        la agenda de otro profesional.
        """
        appointment = await self.uow.appointments.get_by_public_id(
            reference.public_id, actor.store_id
        )
        if not appointment:
            raise AppointmentNotFoundException(reference.public_id)
        if not (own_booking and appointment.client_id == actor.id):
            require_can_manage_appointment(appointment, actor, "repetir esta operacion")
        require_same_operation(
            reference,
            appointment,
            subject_id=actor.id,
            request=request,
            idempotency_key=idempotency_key,
            starts_at=starts_at,
        )
        return appointment

    async def _lock_reschedulable(
        self, public_id: str, actor: User
    ) -> tuple[Appointment, Payment | None]:
        """Turno a reprogramar, lockeado, activo, y su cobro lockeado despues.

        Un turno terminal no se reprograma: volvia a la vida (revision de
        perf/f4-pay, 2026-09-25). El cobro se lockea pegado al turno (regla 7)
        y antes que el profesional; se vence recien en el swap, con el
        horario ya validado.
        """
        await self.uow.appointments.lock_by_public_id(public_id, actor.store_id)
        original = await self.uow.appointments.get_by_public_id(
            public_id, actor.store_id
        )
        if not original:
            raise AppointmentNotFoundException(public_id)
        # Rol y duenio antes que el estado: sin permiso no se informa nada.
        require_can_manage_appointment(original, actor, "reprogramar este turno")
        reject_inactive(original)
        # Antes de lockear el cobro y de cualquier mutacion, evento o
        # invalidacion (decision de Mateo 2026-09-25: opcion A).
        reject_reschedule_with_pending_deposit(original)
        # Un resto vivo (D-20261008-01) quedaria colgado del cancelado y el
        # turno nuevo pediria el precio entero (revision de la PR #137, W2).
        reject_reschedule_with_remainder(
            await self.uow.balance_payments.get_live(original.id, actor.store_id)
        )
        payment = await self.uow.payments.get_by_appointment_locked(
            original.id, actor.store_id
        )
        return original, payment

    async def _require_working_hours(
        self, store_id: str, staff_id: str, starts_at: datetime, ends_at: datetime
    ) -> None:
        """409 ``OUT_OF_SCHEDULE`` si el rango sale de la jornada efectiva.

        Misma regla y mismo codigo que el alta (``staff_can_take_range``):
        las franjas del profesional o, sin ninguna, el horario del local, en
        hora argentina (``working_hours``). Antes el panel movia un turno a
        cualquier hora sin mirar la jornada (2026-09-29).
        """
        if staff_id not in await staff_ids_working_range(
            self.uow.session, store_id, [staff_id], starts_at, ends_at
        ):
            _raise_for_rejection(RangeRejection.OUT_OF_SCHEDULE)

    async def _service_and_staff_of(
        self, original: Appointment, actor: User
    ) -> tuple[Service, Staff]:
        """Servicio y profesional del turno, acotados a la tienda (404 si no)."""
        service = await self.uow.appointments.get_service_by_id(
            original.service_id, actor.store_id
        )
        if not service:
            raise ResourceNotFoundException("Servicio", str(original.service_id))
        staff = await self.uow.appointments.get_staff_by_id(
            original.staff_id, actor.store_id
        )
        if not staff:
            raise ResourceNotFoundException("Profesional", str(original.staff_id))
        return service, staff

    async def _swap_for_new_slot(
        self,
        original: Appointment,
        payment: Payment | None,
        service: Service,
        new_starts_at: datetime,
        ends_at: datetime,
        idempotency_key: str,
        actor: User,
    ) -> Appointment:
        """Vence el cobro vivo del original, lo cancela y agrega el nuevo, con
        auditoria. Sin commit."""
        # El turno nuevo se arma ANTES de cancelar: copia del original el
        # contacto DEL CLIENTE (no el de quien reprograma: se copiaba el del
        # administrador y la confirmacion, el recordatorio y el WhatsApp
        # apuntaban a la tienda misma) y el precio congelado (reprogramar
        # cambia el horario, no re-tarifa al precio de lista de hoy).
        # El estado se lee ANTES de cancelar el original: la copia lo conserva
        # y ``apply_status_transition`` ya lo habria pisado.
        estado_previo = original.status
        new_appointment = _rescheduled_copy(
            original, service, new_starts_at, ends_at, idempotency_key, estado_previo
        )
        original.apply_status_transition(AppointmentStatus.CANCELLED)
        vencido = expire_live_charge(
            self.uow.session,
            payment,
            reason="staff_reschedule",
            released_by=actor.public_id,
        )
        self._publish_slot_released(original, reason="rescheduled")
        await self.uow.audit.log(
            action=AuditAction.STATUS_CHANGE,
            resource_type="Appointment",
            resource_id=original.public_id,
            store_id=original.store_id,
            actor=actor,
            payload_before={"status": "prev"},
            payload_after={
                "status": AppointmentStatus.CANCELLED.value,
                "reason": f"Reprogramado a {new_starts_at.isoformat()}",
                **({"expired_payment_id": vencido.id} if vencido is not None else {}),
            },
        )
        self.uow.appointments.add(new_appointment)
        await self.uow.audit.log(
            action=AuditAction.CREATE,
            resource_type="Appointment",
            resource_id=new_appointment.public_id,
            store_id=new_appointment.store_id,
            actor=actor,
            payload_after={
                "status": new_appointment.status,
                "starts_at": new_starts_at.isoformat(),
                "rescheduled_from": original.public_id,
            },
        )
        return new_appointment

    async def _validate_or_suggest(
        self,
        *,
        store_id: str,
        staff_id: str,
        requested_start: datetime,
        requested_end: datetime,
        conflict: Appointment | None,
        block: StaffBlock | None,
        duration_minutes: int,
        buffer_minutes: int,
    ) -> None:
        """Valida disponibilidad y, si choca, re-lanza con una sugerencia de
        horario (Don Norman: ofrecer una salida al error). Lo comparten ``book``
        y ``reschedule``, que antes duplicaban este bloque casi textual."""
        try:
            self.scheduler.validate_availability(
                requested_start=requested_start,
                requested_end=requested_end,
                conflicting_appointment=conflict,
                overlapping_block=block,
            )
        except (AppointmentConflictException, BlockedScheduleException) as e:
            assert conflict is not None or block is not None
            if conflict is not None:
                search_start = conflict.ends_at
            else:
                assert block is not None
                search_start = block.ends_at
            suggestion = await self._find_suggestion(
                store_id, staff_id, search_start, duration_minutes, buffer_minutes
            )
            if isinstance(e, AppointmentConflictException):
                assert conflict is not None
                raise AppointmentConflictException(
                    conflict_start=conflict.starts_at,
                    conflict_end=conflict.ends_at,
                    suggestion=suggestion,
                )
            assert block is not None
            raise BlockedScheduleException(
                reason=block.note,
                block_start=block.starts_at,
                block_end=block.ends_at,
                suggestion=suggestion,
            )

    async def _find_suggestion(
        self,
        store_id: str,
        staff_id: str,
        start_from: datetime,
        duration_mins: int,
        buffer_minutes: int = 0,
    ) -> datetime | None:
        """
        Encuentra el próximo hueco disponible (max 6 horas adelante).
        Implementa el principio de Don Norman de ofrecer salidas claras al error.

        Respeta el mismo ``buffer_minutes`` que la validación de conflictos, para
        no sugerir un horario que después el alta rechazaría.

        Bloqueos y turnos de toda la ventana se traen en UNA consulta cada uno
        y se recorren en memoria (regla 12, B1-15): antes eran dos consultas
        por intento, hasta 48, con el lock del profesional tomado. Mismo
        criterio que antes: primero bloqueos, despues choques ensanchados por
        el buffer, en orden de inicio.
        """
        duration = timedelta(minutes=duration_mins)
        buffer = timedelta(minutes=buffer_minutes)
        current = ensure_utc_aware(start_from)
        max_search = current + timedelta(hours=6)

        # La ventana cubre todo intento posible: [current, max_search + duracion),
        # y para los turnos ensanchada por el buffer a cada lado.
        blocks = [
            (ensure_utc_aware(block.starts_at), ensure_utc_aware(block.ends_at))
            for block in await self.uow.appointments.list_active_blocks_in_window(
                staff_id, current, max_search + duration, store_id=store_id
            )
        ]
        booked = [
            (ensure_utc_aware(appt.starts_at), ensure_utc_aware(appt.ends_at))
            for appt in await self.uow.appointments.list_active_appointments_in_window(
                staff_id,
                current - buffer,
                max_search + duration + buffer,
                store_id=store_id,
            )
        ]

        while current < max_search:
            end = current + duration

            # 1. Verificar bloqueos
            block_end = next(
                (
                    b_end
                    for b_start, b_end in blocks
                    if b_start < end and b_end > current
                ),
                None,
            )
            if block_end is not None:
                current = block_end
                continue

            # 2. Verificar conflictos
            conflict_end = next(
                (
                    a_end
                    for a_start, a_end in booked
                    if a_start < end + buffer and a_end > current - buffer
                ),
                None,
            )
            if conflict_end is not None:
                # Saltar hasta despues del turno MAS el buffer: si solo saltaramos
                # a ends_at, con buffer > 0 el mismo turno seguiria en conflicto
                # (se extiende 'buffer' mas alla) y current no avanzaria -> loop
                # infinito.
                current = conflict_end + buffer
                continue

            # Si llegamos aquí, el hueco está libre
            return current

        return None


def _self_booking(
    data: AppointmentBookPayload,
    store_id: str,
    service: Service,
    staff: Staff,
    actor: User,
    ends_at: datetime,
) -> Appointment:
    """Turno del panel a nombre del propio actor (client_id=actor.id).

    Es un auto-booking, no un alta para un tercero. Cargar un walk-in (un
    cliente distinto al staff logueado) es el alta del panel para un cliente
    (``POST /appointments/`` con client_name/phone/email: ``book_for_client``
    y ``_client_booking``), que es lo que usa el boton "Nuevo turno" del panel.
    """
    return Appointment(
        id=str(ulid.ULID()),
        store_id=store_id,
        staff_id=staff.id,
        service_id=service.id,
        client_id=actor.id,
        starts_at=data["starts_at"],
        ends_at=ends_at,
        duration_minutes=service.duration_minutes,
        # Congelamos el precio de lista del momento: el reporte de ingresos y
        # el cobro manual usan este valor, no el precio actual del servicio.
        price_amount=Decimal(str(service.price or 0)),
        client_name=(
            f"{actor.first_name or ''} {actor.last_name or ''}".strip() or actor.email
        ),
        client_email=actor.email,
        client_phone=actor.phone,
        notes=data.get("notes"),
        intake_answers=data.get("intake_answers") or {},
        idempotency_key=data.get("idempotency_key"),
        booked_via=BOOKED_VIA_PANEL,
    )


def staff_notes_audit_payload(notes_staff: str | None) -> dict[str, JsonValue]:
    """Lo que la auditoria guarda de ``notes_staff``: que cambio y su largo."""
    return {"notes_staff_changed": True, "notes_staff_length": len(notes_staff or "")}


def _requested_staff(
    qualified: list[Staff], staff_public_id: str | None
) -> list[Staff]:
    """Candidatos del alta: el elegido (422 si no hace el servicio o no es de
    la tienda) o todos los que lo hacen."""
    if not staff_public_id:
        return qualified
    elegido = [m for m in qualified if m.public_id == staff_public_id]
    if not elegido:
        raise ValidationException("El profesional no realiza el servicio seleccionado")
    return elegido


def _client_booking_audit(
    appointment: Appointment, service: Service, staff: Staff, *, outside_schedule: bool
) -> dict[str, JsonValue]:
    """Lo que la auditoria guarda del alta del panel para un cliente."""
    return {
        "status": appointment.status,
        "starts_at": appointment.starts_at.isoformat(),
        "ends_at": appointment.ends_at.isoformat(),
        "service_id": service.public_id,
        "staff_id": staff.public_id,
        "source": "panel_for_client",
        "outside_schedule": outside_schedule,
    }


def _raise_for_rejection(rejection: RangeRejection | None) -> None:
    """Mismos codigos que la reprogramacion del cliente (``_check_new_slot``)."""
    if rejection is RangeRejection.OUT_OF_SCHEDULE:
        raise AppException(
            message="El profesional no atiende en ese horario",
            http_status=HTTPStatus.CONFLICT,
            error_code="OUT_OF_SCHEDULE",
        )
    if rejection is RangeRejection.BLOCKED:
        raise AppException(
            message="Ese horario esta bloqueado en la agenda",
            http_status=HTTPStatus.CONFLICT,
            error_code="SCHEDULE_BLOCKED",
        )
    if rejection is RangeRejection.TAKEN:
        raise AppointmentConflictException()


def _client_booking(
    data: ClientBookingPayload,
    store_id: str,
    service: Service,
    staff: Staff,
    client: User,
    starts_at: datetime,
    ends_at: datetime,
) -> Appointment:
    """Turno del panel para un cliente (FF-04): confirmado, sin retencion."""
    email = data.get("client_email")
    return Appointment(
        id=str(ulid.ULID()),
        store_id=store_id,
        staff_id=staff.id,
        service_id=service.id,
        client_id=client.id,
        starts_at=starts_at,
        ends_at=ends_at,
        duration_minutes=service.duration_minutes,
        # Precio de lista congelado, como el resto de las altas del panel.
        price_amount=Decimal(str(service.price or 0)),
        # Snapshot de ESTA reserva (mismo criterio que el portal): el nombre de
        # la ficha, y el email que dejaron ahora sin pisar el de la ficha.
        client_name=client.full_name or data["client_name"],
        client_email=normalize_email(email) if email else client.email,
        client_phone=client.phone,
        notes=data.get("notes"),
        intake_answers={},
        idempotency_key=data["idempotency_key"],
        # Sin sena: nace confirmado y sin ``expires_at`` (no hay retencion que
        # vencer; el job de expiracion no lo toca).
        status=AppointmentStatus.CONFIRMED.value,
        expires_at=None,
        # El personal no es el cliente dando su consentimiento: el alta del
        # panel no pide ``accepts_terms`` y no inventa uno (PV-09 es del portal).
        terms_accepted_at=None,
        booked_via=BOOKED_VIA_PANEL,
    )


def _rescheduled_copy(
    original: Appointment,
    service: Service,
    new_starts_at: datetime,
    ends_at: datetime,
    idempotency_key: str,
    estado_previo: str,
) -> Appointment:
    # Mismo criterio que el portal (``public_api.service._rescheduled_copy``,
    # AUD2-B1-14; al panel en AUD2-POST-05, 2026-09-23): el turno movido
    # conserva el estado del original. Antes nacia con el default de la
    # columna y un confirmado volvia a "pendiente de confirmar" sin aviso. A
    # esta altura el cobro vivo del original (un link del panel) ya se vencio
    # (``_swap_for_new_slot``) y el nuevo nace sin cobro: un ``confirmed``
    # sigue confirmado sin retencion y un ``pending`` sigue ``pending``. Un
    # ``pending_payment`` no llega aca: su sena requerida no se pierde, se
    # rechaza antes con 409 ``DEPOSIT_PENDING_RESCHEDULE_DENIED``
    # (``reject_reschedule_with_pending_deposit``, decision de Mateo
    # 2026-09-25: opcion A). Si el original tenia retencion, el nuevo nace
    # con ``expires_at = new_starts_at`` (vence al inicio si nadie lo
    # confirma); el alta del panel no retiene y moverlo tampoco. Desde el
    # 2026-10-20 el alta publica sin cobro nace confirmada (decision de
    # Mateo): un ``pending`` retenido es uno del portal de antes.
    confirmado = estado_previo == AppointmentStatus.CONFIRMED.value
    retenido = not confirmado and original.expires_at is not None
    return Appointment(
        status=(
            AppointmentStatus.CONFIRMED.value
            if confirmado
            else AppointmentStatus.PENDING.value
        ),
        expires_at=new_starts_at if retenido else None,
        id=str(ulid.ULID()),
        store_id=original.store_id,
        staff_id=original.staff_id,
        service_id=original.service_id,
        client_id=original.client_id,
        starts_at=new_starts_at,
        ends_at=ends_at,
        duration_minutes=int((ends_at - new_starts_at).total_seconds() // 60),
        price_amount=(
            original.price_amount
            if original.price_amount is not None
            else Decimal(str(service.price or 0))
        ),
        # Los adicionales congelados viajan con el turno: el total de arriba
        # ya los incluye (decision de Mateo, 2026-10-14).
        addons_amount=original.addons_amount or Decimal("0.00"),
        addons_snapshot=original.addons_snapshot,
        # Y los servicios extra (decision de Mateo, 2026-10-16): el rango
        # ``ends_at`` ya cubre su duracion.
        extra_services_amount=original.extra_services_amount or Decimal("0.00"),
        extra_services_snapshot=original.extra_services_snapshot,
        client_name=original.client_name,
        client_email=original.client_email,
        client_phone=original.client_phone,
        notes=original.notes,
        # La nota interna tambien, aunque quien mueve no la pueda leer (#412):
        # se copia de la fila y la respuesta la filtra ``internal_notes_for``.
        notes_staff=original.notes_staff,
        intake_answers=original.intake_answers or {},
        idempotency_key=idempotency_key,
        # Lo movio la tienda: el turno nuevo es del panel aunque el original
        # haya entrado por el portal (S5). "Mis turnos" conserva el origen
        # (``public_api.service._rescheduled_copy``).
        booked_via=BOOKED_VIA_PANEL,
    )
