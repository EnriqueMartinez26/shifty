"""
AppointmentRepository — Acceso puro a datos.

Responsabilidad única: ejecutar queries contra la base de datos.
NO contiene lógica de negocio, validaciones de dominio ni commits
(excepto cuando actúa como operación técnica atómica y simple).
El commit siempre lo realiza la capa de Servicios.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, NamedTuple, TypeAlias

from sqlalchemy import Select, Subquery, and_, or_, select, func, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from core.database import _apply_tenant_context
from core.keyset import after_key_nulls_last, before_key
from core.utils import local_to_utc
from infrastructure.persistence.models.appointment import (
    BOOKED_VIA_PORTAL,
    MAX_APPOINTMENT_SPAN,
)
from modules.appointments.model import Appointment, AppointmentStatus
from modules.payments.service import ACTIVE_APPOINTMENT_STATUSES
from modules.appointments.schemas import AppointmentFilterParams
from modules.payments.model import (
    LIVE_CHARGE_PAYMENT_STATUSES,
    AppointmentBalancePayment,
    OutboxMessage,
    Payment,
)
from modules.payments.repository import (
    live_balance_payment_join,
    live_charge_provider_of,
    remaining_balance_of,
)
from modules.services.model import Service
from modules.staff.model import Staff, StaffBlock
from modules.stores.model import Store
from modules.users.model import User

AppointmentAgendaRow: TypeAlias = tuple[Appointment, Service, Staff, User]
# Fila de la busqueda: del profesional solo ``id`` y ``display_name`` (F3-06),
# para no disparar las relaciones de ``Staff`` en cada pagina.
# Turno, servicio, id y nombre del profesional, cliente, y el cobro del turno
# (``SearchCharge``). El cobro lo lee Cobros para precargar el importe y
# mostrar lo pagado (2026-10-08, decision de Mateo) y el saldo restante
# (D-20261008-01).


class SearchCharge(NamedTuple):
    """El cobro de un turno de la busqueda, de la MISMA consulta (regla 12).

    ``payment_*``: el cobro del turno (``None`` si no tiene; a lo sumo uno por
    ``uq_payments_store_appointment``). ``remainder_*``: el resto vivo, pagado
    aparte (``None`` si no hay; a lo sumo uno por
    ``uq_appointment_balance_payments_live``). ``remaining_amount``: el saldo,
    calculado en SQL (``payments.repository.remaining_balance_of``).
    """

    payment_status: str | None
    payment_amount: Decimal | None
    remaining_amount: Decimal
    remainder_amount: Decimal | None
    remainder_method: str | None
    remainder_created_at: datetime | None
    payment_provider: str | None

    def is_pending_deposit_of(self, appointment: Appointment) -> bool:
        """El turno depende de este cobro vivo: es una sena pendiente (#405).

        La misma regla en SQL esta en ``_search_conditions``. No compara
        importes. Un cobro vivo sobre un turno ya confirmado (link del panel)
        no es una sena pendiente.
        """
        return (
            appointment.status == AppointmentStatus.PENDING_PAYMENT.value
            and self.payment_status in LIVE_CHARGE_PAYMENT_STATUSES
        )


AppointmentSearchRow: TypeAlias = tuple[
    Appointment, Service, str, str, User, SearchCharge
]


# Clave de una fila en el orden de la busqueda: instante (``None`` solo en el
# modo de senas pendientes, sin vencimiento) e id.
SearchKey: TypeAlias = tuple[datetime | None, str]


class SearchPage(NamedTuple):
    """Una pagina de la busqueda: total (``None`` si no se pidio), filas y si
    hay otra despues de la ultima."""

    total: int | None
    rows: list[AppointmentSearchRow]
    has_more: bool


AppointmentReminderRow: TypeAlias = tuple[Appointment, Service, Staff, User, Store]


# Columnas de reclamo de recordatorio que acepta ``get_upcoming_for_reminders``:
# ``getattr`` sobre el modelo con un nombre de afuera no puede quedar abierto.
REMINDER_COLUMNS = frozenset({"reminder_24h_sent_at", "reminder_2h_sent_at"})


def appointment_overlap(
    store_id: str, starts_at: datetime, ends_at: datetime
) -> ColumnElement[bool]:
    """Turno de la tienda que solapa ``[starts_at, ends_at)``, con las dos cotas.

    F1-13 (R7-02, 2026-09-24): ``starts_at < fin AND ends_at > inicio`` solo
    acota por ARRIBA sobre un indice que empieza por ``starts_at``, y la
    consulta recorria toda la historia del profesional, tambien bajo el
    ``FOR UPDATE`` del alta. La cota inferior sale del tope de duracion que
    garantiza la base (``MAX_APPOINTMENT_SPAN``, ``ck_appointments_max_span``):
    un turno que termina despues de ``inicio`` empezo despues de
    ``inicio - MAX_APPOINTMENT_SPAN``. ``store_id`` es lo que deja usar los
    indices compuestos bajo RLS (el predicado de la politica nunca es
    condicion de indice; el GiST tampoco sirve: ``&&`` no es leakproof).

    No filtra estado ni profesional: eso lo agrega cada consulta. Quien
    necesita el buffer ensancha el rango antes de llamar.
    """
    return and_(
        Appointment.store_id == store_id,
        Appointment.starts_at < ends_at,
        Appointment.ends_at > starts_at,
        Appointment.starts_at > starts_at - MAX_APPOINTMENT_SPAN,
    )


def active_block_overlap(
    store_id: str, starts_at: datetime, ends_at: datetime
) -> ColumnElement[bool]:
    """Bloqueo activo de la tienda que solapa ``[starts_at, ends_at)``.

    Un bloqueo puede durar hasta 366 dias (``MAX_BLOCK_DURATION``), asi que la
    cota inferior no sale de un tope: es ``end_time > inicio``, condicion del
    indice ``ix_appointment_blocks_store_staff_end`` (store_id, staff_id,
    end_time), que deja afuera todo bloqueo ya terminado (F1-13).
    """
    return and_(
        block_overlap(store_id, starts_at, ends_at),
        StaffBlock.is_active.is_(True),
    )


def block_overlap(
    store_id: str, starts_at: datetime, ends_at: datetime
) -> ColumnElement[bool]:
    """Bloqueo de la tienda, activo o no, que solapa ``[starts_at, ends_at)``.

    Las mismas cotas que ``active_block_overlap`` (tienda y ``end_time >
    inicio``) sin filtrar el estado: el listado de la agenda (F4-07) puede
    pedir tambien los desactivados.
    """
    return and_(
        StaffBlock.store_id == store_id,
        StaffBlock.starts_at < ends_at,
        StaffBlock.ends_at > starts_at,
    )


class RecentPortalRow(NamedTuple):
    """Fila de "Reservas recientes del portal" (S6, 2026-10-22)."""

    id: str
    client_name: str
    client_phone: str | None
    starts_at: datetime
    created_at: datetime
    status: str
    extra_services_snapshot: Any
    service_name: str
    staff_name: str


class AppointmentRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    # ------------------------------------------------------------------
    # Lookups de recursos relacionados
    # ------------------------------------------------------------------

    async def get_service_by_public_id(
        self, public_id: str, store_id: str
    ) -> Service | None:
        res = await self.db.execute(
            select(Service).where(
                Service.public_id == public_id, Service.store_id == store_id
            )
        )
        return res.scalar_one_or_none()

    async def get_service_by_id(self, service_id: str, store_id: str) -> Service | None:
        res = await self.db.execute(
            select(Service).where(
                Service.id == service_id, Service.store_id == store_id
            )
        )
        return res.scalar_one_or_none()

    async def get_staff_by_public_id(
        self, public_id: str, store_id: str
    ) -> Staff | None:
        res = await self.db.execute(
            select(Staff).where(Staff.id == public_id, Staff.store_id == store_id)
        )
        return res.scalar_one_or_none()

    async def get_staff_by_id(self, staff_id: str, store_id: str) -> Staff | None:
        res = await self.db.execute(
            select(Staff).where(Staff.id == staff_id, Staff.store_id == store_id)
        )
        return res.scalar_one_or_none()

    async def get_store_by_id(self, store_id: str) -> Store | None:
        res = await self.db.execute(select(Store).where(Store.id == store_id))
        return res.scalar_one_or_none()

    async def get_store_buffer_minutes(self, store_id: str) -> int:
        """Hueco obligatorio entre turnos de la tienda (0 si no aplica)."""
        res = await self.db.execute(
            select(Store.buffer_minutes).where(Store.id == store_id)
        )
        return res.scalar_one_or_none() or 0

    async def get_by_public_id(
        self, public_id: str, store_id: str
    ) -> Appointment | None:
        from sqlalchemy.orm import joinedload

        res = await self.db.execute(
            select(Appointment)
            .options(
                joinedload(Appointment.service),
                joinedload(Appointment.staff),
                joinedload(Appointment.client),
            )
            .where(Appointment.id == public_id, Appointment.store_id == store_id)
        )
        return res.scalar_one_or_none()

    async def lock_by_public_id(self, public_id: str, store_id: str) -> None:
        """Bloqueo pesimista (SELECT ... FOR UPDATE) sobre la fila del turno.

        Se toma por separado y antes de ``get_by_public_id`` porque ese metodo
        usa ``joinedload``, que arma OUTER JOINs, y Postgres rechaza FOR UPDATE
        sobre el lado nullable de un outer join.

        Filtra por tienda igual que ``get_by_public_id`` (AUD2-B1-09): el
        ``store_id`` estaba en la firma y no se usaba. Con RLS la fila ajena no
        es visible y no habia fuga, pero §2 pide las DOS capas, y en SQLite
        -donde corre toda la suite de integracion- no hay RLS que respalde.
        """
        await self.db.execute(
            select(Appointment.id)
            .where(Appointment.id == public_id, Appointment.store_id == store_id)
            .with_for_update()
        )

    def add(self, appointment: Appointment) -> None:
        """
        Agrega la entidad de turno a la sesión de persistencia actual.
        No se hace commit ni flush; eso es responsabilidad del Unit of Work.
        """
        self.db.add(appointment)

    # ------------------------------------------------------------------
    # Verificaciones de concurrencia y conflictos
    # ------------------------------------------------------------------

    async def lock_staff_row(self, staff_id: str) -> str | None:
        """
        Bloqueo pesimista (SELECT … FOR UPDATE) sobre la fila del staff.
        Previene overbooking en escenarios de alta concurrencia.
        Siempre se llama dentro de una transacción abierta (por get_db).

        Devuelve la tienda del profesional (``None`` si no lo ve): las lecturas
        bajo el lock filtran por ella para llegar a los indices (F1-13).
        """
        res = await self.db.execute(
            select(Staff.store_id).where(Staff.id == staff_id).with_for_update()
        )
        return res.scalar_one_or_none()

    async def lock_and_read_range(
        self,
        staff_id: str,
        starts_at: datetime,
        ends_at: datetime,
        *,
        buffer_minutes: int,
        exclude_appointment_id: str | None = None,
    ) -> tuple[StaffBlock | None, Appointment | None]:
        """Choca este rango con la agenda del profesional? Unica respuesta (S-07).

        Toma el ``FOR UPDATE`` del profesional y, BAJO el lock (regla 4), lee
        el primer bloqueo activo que solapa y el primer turno activo que choca
        (ensanchado por ``buffer_minutes`` a cada lado, sin contar
        ``exclude_appointment_id``: el turno que se esta moviendo). Devuelve
        los dos; que hacer con ellos (sugerencia, codigo de error) es de cada
        llamador. La usan el panel (``AppointmentService``) y el portal
        (``PublicRepository``), que antes tenian cada uno su copia.
        """
        store_id = await self.lock_staff_row(staff_id)
        if store_id is None:
            # Profesional invisible (otra tienda bajo RLS): no hay agenda que
            # leer. Es lo mismo que devolvian las lecturas antes de F1-13.
            return None, None
        block = await self.get_overlapping_block(
            staff_id, starts_at, ends_at, store_id=store_id
        )
        conflict = await self.get_conflicting_appointment(
            staff_id,
            starts_at,
            ends_at,
            store_id=store_id,
            exclude_appointment_id=exclude_appointment_id,
            buffer_minutes=buffer_minutes,
        )
        return block, conflict

    async def lock_staff_rows(self, staff_ids: list[str]) -> None:
        """``FOR UPDATE`` sobre varios profesionales, en orden total por id.

        Una sola sentencia ``... WHERE id IN (...) ORDER BY id FOR UPDATE``:
        Postgres toma los locks en el orden de salida, asi que dos
        transacciones que lockean conjuntos solapados nunca se esperan en
        ciclo (S-11). Lockearlos de a uno en el orden de otra consulta (sin
        ``ORDER BY``) permitia el deadlock entre dos altas de bloqueos.

        Orden de locks vigente y riesgo residual (S-18, documentado; no se
        reordena):

        - Alta de bloqueos: profesionales (aca, por id) -> turnos del rango
          (``list_active_overlapping(lock=True)``).
        - Reprogramar (panel y cliente): turno original -> profesional. No se
          invierte porque el estado del turno se valida bajo su lock antes de
          tocar la agenda; cambiarlo cambia el orden de validacion.
        - Alta publica: un profesional por vez en orden de desempate; solo
          toma un segundo si el primero falla la relectura bajo lock.

        Si una reprogramacion de un turno que cae en el rango se cruza con un
        alta de bloqueos, o el segundo lock del alta publica con un cierre de
        tienda, Postgres detecta el ciclo y aborta una transaccion (40P01):
        el handler de ``main.py`` responde 409 neutro y el cliente reintenta.
        """
        if not staff_ids:
            return
        await self.db.execute(
            select(Staff.id)
            .where(Staff.id.in_(staff_ids))
            .order_by(Staff.id)
            .with_for_update()
        )

    async def get_conflicting_appointment(
        self,
        staff_id: str,
        starts_at: datetime,
        ends_at: datetime,
        *,
        store_id: str,
        exclude_appointment_id: str | None = None,
        buffer_minutes: int = 0,
    ) -> Appointment | None:
        """
        Retorna el primer turno que solape con el rango [starts_at, ends_at).
        Implementa la fórmula oficial de Sentinel: starts_at < :nuevo.ends_at AND ends_at > :nuevo.starts_at

        ``buffer_minutes`` es el hueco obligatorio entre turnos (limpieza,
        preparación): se ensancha la ventana del turno nuevo ese tanto a cada
        lado, de modo que quede al menos ``buffer`` de separación con cualquier
        turno vecino.

        Sin ``joinedload(service)``: los llamadores solo leen ``starts_at`` y
        ``ends_at`` del choque (S-07; el eager load armaba un JOIN inutil).
        """
        # Fórmula de solapamiento (Sentinel 2.2), ensanchada por el buffer:
        # existente.starts_at < nuevo.ends_at + buffer
        # existente.ends_at   > nuevo.starts_at - buffer
        # con la tienda y la cota inferior de appointment_overlap (F1-13).
        buffer = timedelta(minutes=buffer_minutes)
        conditions = [
            Appointment.staff_id == staff_id,
            Appointment.status.in_(list(ACTIVE_APPOINTMENT_STATUSES)),
            appointment_overlap(store_id, starts_at - buffer, ends_at + buffer),
        ]

        query = (
            select(Appointment)
            .where(and_(*conditions))
            .order_by(Appointment.starts_at.asc())
            .limit(1)
        )

        if exclude_appointment_id is not None:
            query = query.where(Appointment.id != exclude_appointment_id)

        res = await self.db.execute(query)
        return res.scalar_one_or_none()

    async def list_active_overlapping(
        self,
        store_id: str,
        staff_ids: list[str],
        ranges: list[tuple[datetime, datetime]],
        *,
        lock: bool = False,
    ) -> list[Appointment]:
        """Turnos activos de esos profesionales que solapan alguno de los rangos.

        Un solo SELECT con ``in_()`` y un OR de rangos (sin N+1), con servicio,
        profesional y cliente cargados para armar avisos. Con ``lock`` toma
        ``FOR UPDATE`` solo sobre appointments (Postgres rechaza FOR UPDATE
        sobre el lado nullable de un OUTER JOIN).
        """
        if not staff_ids or not ranges:
            return []
        from sqlalchemy.orm import joinedload

        overlaps = or_(
            *[
                and_(Appointment.starts_at < ends_at, Appointment.ends_at > starts_at)
                for starts_at, ends_at in ranges
            ]
        )
        # El OR de rangos queda como filtro; el sobre de todos los rangos es la
        # condicion de indice, con las dos cotas de appointment_overlap (F1-13):
        # un alta de bloqueos recurrentes no recorre la historia del profesional.
        envolvente = appointment_overlap(
            store_id,
            min(inicio for inicio, _ in ranges),
            max(fin for _, fin in ranges),
        )
        stmt = (
            select(Appointment)
            .options(
                joinedload(Appointment.service),
                joinedload(Appointment.staff),
                joinedload(Appointment.client),
            )
            .where(
                envolvente,
                Appointment.staff_id.in_(staff_ids),
                Appointment.status.in_(list(ACTIVE_APPOINTMENT_STATUSES)),
                overlaps,
            )
            .order_by(Appointment.starts_at.asc())
        )
        if lock:
            stmt = stmt.with_for_update(of=Appointment)
        res = await self.db.execute(stmt)
        return list(res.scalars().unique().all())

    async def get_overlapping_block(
        self,
        staff_id: str,
        starts_at: datetime,
        ends_at: datetime,
        *,
        store_id: str,
    ) -> StaffBlock | None:
        """Retorna el primer StaffBlock que solape con el rango dado.

        ``limit(1)`` porque puede haber mas de uno (dos bloqueos solapados del
        mismo profesional): sin el, ``scalar_one_or_none`` levantaba
        ``MultipleResultsFound`` y la reserva salia 500 (B1-02).

        ``store_id`` es obligatorio: en los consumidores que corren con bypass
        de RLS (el outbox de la lista de espera) es la unica capa de
        aislamiento (§2, AUD2-POST-03), y en todos es el camino al indice
        (F1-13).
        """
        res = await self.db.execute(
            select(StaffBlock)
            .where(
                StaffBlock.staff_id == staff_id,
                active_block_overlap(store_id, starts_at, ends_at),
            )
            .limit(1)
        )
        return res.scalar_one_or_none()

    async def list_store_blocks(
        self,
        store_id: str,
        *,
        window: tuple[datetime, datetime] | None,
        include_inactive: bool,
    ) -> list[StaffBlock]:
        """Bloqueos de la tienda para la agenda (``GET /appointment-blocks/``).

        ``window``: solo los que solapan ``[inicio, fin)`` (F4-07), por el
        indice de ``end_time``; ``None`` es toda la historia, como antes de
        F4-07. ``StaffBlock`` no tiene relaciones: nada que cargar aparte.
        """
        query = select(StaffBlock).where(StaffBlock.store_id == store_id)
        if window is not None:
            query = query.where(block_overlap(store_id, *window))
        if not include_inactive:
            query = query.where(StaffBlock.is_active.is_(True))
        res = await self.db.execute(query.order_by(StaffBlock.start_time.asc()))
        return list(res.scalars().all())

    async def list_active_blocks_in_window(
        self,
        staff_id: str,
        window_start: datetime,
        window_end: datetime,
        *,
        store_id: str,
    ) -> list[StaffBlock]:
        """Bloqueos activos del profesional que solapan la ventana, por inicio.

        Una sola consulta para que ``_find_suggestion`` recorra en memoria en
        vez de preguntar por cada hueco (regla 12, B1-15).
        """
        res = await self.db.execute(
            select(StaffBlock)
            .where(
                StaffBlock.staff_id == staff_id,
                active_block_overlap(store_id, window_start, window_end),
            )
            .order_by(StaffBlock.starts_at.asc())
        )
        return list(res.scalars().all())

    async def list_active_appointments_in_window(
        self,
        staff_id: str,
        window_start: datetime,
        window_end: datetime,
        *,
        store_id: str,
    ) -> list[Appointment]:
        """Turnos activos del profesional que solapan la ventana, por inicio.

        Mismo filtro de estados que ``get_conflicting_appointment`` (B1-15).
        """
        res = await self.db.execute(
            select(Appointment)
            .where(
                Appointment.staff_id == staff_id,
                Appointment.status.in_(list(ACTIVE_APPOINTMENT_STATUSES)),
                appointment_overlap(store_id, window_start, window_end),
            )
            .order_by(Appointment.starts_at.asc())
        )
        return list(res.scalars().all())

    # ------------------------------------------------------------------
    # Listados
    # ------------------------------------------------------------------

    async def get_by_date(
        self, target_date: date, store_id: str
    ) -> list[AppointmentAgendaRow]:
        """Lista turnos de una fecha para la agenda diaria.

        La fecha es un dia calendario argentino, no una ventana UTC (regla
        24): cortar en UTC mandaba los turnos de 21:00 a 23:59 locales a la
        agenda del dia siguiente (B1-08). Mismo criterio que availability.

        ``store_id`` es obligatorio (B1-09): RLS es la garantia y este filtro
        la defensa en profundidad (CLAUDE.md §2); sin el, un contexto de
        tenant sin aplicar devolvia la agenda de todas las tiendas.
        """
        day_start = local_to_utc(target_date, time.min)
        day_end = local_to_utc(target_date + timedelta(days=1), time.min)

        result = await self.db.execute(
            select(Appointment, Service, Staff, User)
            .join(Service, Appointment.service_id == Service.id)
            .join(Staff, Appointment.staff_id == Staff.id)
            .join(User, Appointment.client_id == User.id)
            .where(
                Appointment.store_id == store_id,
                Appointment.starts_at >= day_start,
                Appointment.starts_at < day_end,
            )
            .order_by(Appointment.starts_at.asc())
        )
        return [(row[0], row[1], row[2], row[3]) for row in result.all()]

    async def list_recent_portal(
        self,
        store_id: str,
        *,
        created_since: datetime,
        now: datetime,
        limit: int,
    ) -> list[RecentPortalRow]:
        """Turnos futuros activos del portal creados desde ``created_since``.

        El mas nuevo primero (desempata por id). ``store_id`` explicito ademas
        de RLS (CLAUDE.md §2): con la cota ``starts_at > now`` lo recorre
        ``ix_appointments_store_starts_at`` sobre la agenda futura de la
        tienda, que el portal acota a 120 dias. Sin indice propio: lo pide un
        administrador a mano, no es una consulta caliente.
        """
        res = await self.db.execute(
            select(
                Appointment.id,
                Appointment.client_name,
                Appointment.client_phone,
                Appointment.starts_at,
                Appointment.created_at,
                Appointment.status,
                Appointment.extra_services_snapshot,
                Service.name,
                Staff.display_name,
            )
            .join(Service, Appointment.service_id == Service.id)
            .join(Staff, Appointment.staff_id == Staff.id)
            .where(
                Appointment.store_id == store_id,
                Appointment.booked_via == BOOKED_VIA_PORTAL,
                Appointment.status.in_(sorted(ACTIVE_APPOINTMENT_STATUSES)),
                Appointment.starts_at > now,
                Appointment.created_at >= created_since,
            )
            .order_by(Appointment.created_at.desc(), Appointment.id.desc())
            .limit(limit)
        )
        return [RecentPortalRow(*row) for row in res.all()]

    # ------------------------------------------------------------------
    # Búsqueda avanzada con filtros dinámicos
    # ------------------------------------------------------------------

    @staticmethod
    def _search_conditions(
        filters: AppointmentFilterParams, store_id: str
    ) -> list[ColumnElement[bool]]:
        """Filtros de la busqueda que leen solo columnas de ``appointments``."""
        conditions: list[ColumnElement[bool]] = [Appointment.store_id == store_id]
        if filters.staff_id:
            # ``Staff.id`` es la FK del turno: no hace falta el join.
            conditions.append(Appointment.staff_id == filters.staff_id)
        if filters.statuses:
            conditions.append(Appointment.status.in_(filters.statuses))
        # Rango de fechas en dias calendario argentinos (regla 24), como la
        # agenda diaria; antes cortaba en UTC y ademas con datetimes naive.
        if filters.from_date:
            conditions.append(
                Appointment.starts_at >= local_to_utc(filters.from_date, time.min)
            )
        if filters.to_date:
            conditions.append(
                Appointment.starts_at
                < local_to_utc(filters.to_date + timedelta(days=1), time.min)
            )
        if filters.pending_deposits:
            conditions.append(
                Appointment.status == AppointmentStatus.PENDING_PAYMENT.value
            )
            # Sena pendiente: ``SearchCharge.is_pending_deposit_of`` en SQL.
            conditions.append(
                live_charge_provider_of(Appointment.id, store_id).is_not(None)
            )
        return conditions

    @staticmethod
    def _search_order(filters: AppointmentFilterParams) -> tuple[Any, Any]:
        """Orden total de la busqueda; el ``id`` desempata en los dos modos."""
        if filters.pending_deposits:
            return Appointment.expires_at.asc().nulls_last(), Appointment.id.asc()
        return Appointment.starts_at.desc(), Appointment.id.desc()

    @staticmethod
    def _after_condition(
        filters: AppointmentFilterParams, after: SearchKey
    ) -> ColumnElement[bool]:
        """Filas que siguen a la clave ``after`` en ``_search_order``."""
        instante, row_id = after
        if filters.pending_deposits:
            return after_key_nulls_last(
                Appointment.expires_at, Appointment.id, instante, row_id
            )
        if instante is None:
            raise ValueError("la clave por fecha del turno exige un instante")
        return before_key(Appointment.starts_at, Appointment.id, instante, row_id)

    @staticmethod
    def _client_name_condition(
        filters: AppointmentFilterParams,
    ) -> ColumnElement[bool] | None:
        if not filters.client_name:
            return None
        term = f"%{filters.client_name.strip()}%"
        return or_(
            User.first_name.ilike(term),
            User.last_name.ilike(term),
            User.email.ilike(term),
        )

    @staticmethod
    def _search_base(
        columns: list[Any],
        conditions: list[ColumnElement[bool]],
        by_client: ColumnElement[bool] | None,
        service_public_id: str | None,
        store_id: str,
    ) -> Select[Any]:
        """Filas de la busqueda leyendo solo ``appointments`` (y lo que filtra).

        Base del total y de las claves de la pagina (F3-06/F3-08): los joins
        entran solo si filtran, ``services`` para ``service_id`` (se filtra
        por su ``public_id``) y ``users`` para ``client_name``.

        Pertenencia UNICA para el total y la pagina: el turno tiene un cliente
        que es usuario de ESTA tienda. Sin filtro de nombre es un ``EXISTS``
        por la PK de ``users`` (semi-join barato, sin traer columnas); con
        filtro, el join lleva el mismo ``users.store_id``. Antes el total
        exigia solo ``client_id IS NOT NULL`` y la pagina hacia inner join a
        ``users`` (acotado por tienda bajo RLS): un cliente de otra tienda
        contaba en el total y no aparecia en ninguna pagina, y ``total`` y
        ``next_cursor`` podian contradecir a la pagina.
        """
        query = select(*columns).select_from(Appointment)
        if service_public_id:
            query = query.join(Service, Appointment.service_id == Service.id).where(
                Service.public_id == service_public_id
            )
        if by_client is not None:
            query = query.join(
                User,
                and_(Appointment.client_id == User.id, User.store_id == store_id),
            ).where(by_client)
        else:
            query = query.where(
                select(User.id)
                .where(User.id == Appointment.client_id, User.store_id == store_id)
                .exists()
            )
        return query.where(*conditions)

    async def search_appointments(
        self,
        filters: AppointmentFilterParams,
        store_id: str,
        *,
        include_total: bool = True,
        after: SearchKey | None = None,
    ) -> SearchPage:
        """
        Búsqueda avanzada con filtros dinámicos y paginación.
        Solo construye la query; no interpreta resultados.

        ``store_id`` es obligatorio: sin el, la busqueda devolvia turnos de
        todas las tiendas de la instalacion.

        - Total (F3-06, R2-05): ``count(appointments.id)`` sobre la base
          angosta; antes era ``count(*)`` sobre la consulta de la pagina
          entera con sus cuatro entidades. ``include_total=False`` no cuenta
          (``None``): el panel lo pide solo en la primera pagina.
        - Pagina: primero las claves de la pagina sobre la base angosta
          (indice ``(store_id, starts_at)``), despues las entidades de ESAS
          filas. Con los joins en la misma consulta, bajo RLS el planner
          subestima las filas y ordena todo el historial del profesional.
        - ``after`` (F3-08, R7-11): la clave ``(starts_at, id)`` de la ultima
          fila vista; la pagina arranca justo despues, sin ``OFFSET`` (que lee
          y descarta todo lo saltado). Se pide una fila de mas para saber si
          hay pagina siguiente sin otra consulta.

        Orden ``(starts_at, id)`` descendente: el ``id`` desempata turnos a la
        misma hora para que las paginas no repitan ni salteen filas.

        ``filters.pending_deposits`` (#405): solo las senas pendientes, con
        orden y clave ``(expires_at, id)`` ascendentes y los nulos al final.
        """
        conditions = self._search_conditions(filters, store_id)
        by_client = self._client_name_condition(filters)
        base: dict[str, Any] = {
            "conditions": conditions,
            "by_client": by_client,
            "service_public_id": filters.service_id,
            "store_id": store_id,
        }
        total = None
        if include_total:
            conteo = self._search_base([func.count(Appointment.id)], **base)
            total = int((await self.db.execute(conteo)).scalar_one())

        orden = self._search_order(filters)
        claves = self._search_base([Appointment.id], **base).order_by(*orden)
        if after is not None:
            claves = claves.where(self._after_condition(filters, after))
        else:
            claves = claves.offset((filters.page - 1) * filters.page_size)
        pagina = claves.limit(filters.page_size + 1).subquery("pagina")
        rows = await self._search_page_rows(pagina, store_id, orden)
        return SearchPage(
            total=total,
            rows=rows[: filters.page_size],
            has_more=len(rows) > filters.page_size,
        )

    async def _search_page_rows(
        self, pagina: Subquery, store_id: str, orden: tuple[Any, Any]
    ) -> list[AppointmentSearchRow]:
        """Las entidades de las filas de UNA pagina de la busqueda, en su orden.

        El cobro del turno y su resto vivo entran en la MISMA consulta (regla
        12) por LEFT JOIN: a lo sumo uno de cada uno por turno
        (``uq_payments_store_appointment``,
        ``uq_appointment_balance_payments_live``), los dos con ``store_id`` por
        defensa en profundidad (CLAUDE.md §2). Lo lee Cobros para precargar el
        importe, mostrar lo pagado (2026-10-08) y el saldo (D-20261008-01).
        """
        result = await self.db.execute(
            select(
                Appointment,
                Service,
                Staff.id,
                Staff.display_name,
                User,
                Payment.status,
                Payment.amount,
                remaining_balance_of(),
                AppointmentBalancePayment.amount,
                AppointmentBalancePayment.method,
                AppointmentBalancePayment.created_at,
                Payment.provider,
            )
            .join(pagina, Appointment.id == pagina.c.id)
            .join(Service, Appointment.service_id == Service.id)
            .join(Staff, Appointment.staff_id == Staff.id)
            .join(User, Appointment.client_id == User.id)
            .outerjoin(
                Payment,
                and_(
                    Payment.appointment_id == Appointment.id,
                    Payment.store_id == store_id,
                ),
            )
            .outerjoin(
                AppointmentBalancePayment,
                live_balance_payment_join(Appointment.id, store_id),
            )
            .where(Appointment.store_id == store_id)
            .order_by(*orden)
        )
        return [
            (
                appointment,
                service,
                staff_id,
                staff_name,
                client,
                SearchCharge(*cobro),
            )
            for (
                appointment,
                service,
                staff_id,
                staff_name,
                client,
                *cobro,
            ) in result.all()
        ]

    # ------------------------------------------------------------------
    # Consulta para recordatorios automáticos (Celery Beat)
    # ------------------------------------------------------------------

    async def get_upcoming_for_reminders(
        self,
        starts_after: datetime,
        starts_before: datetime,
        *,
        pending_column: str,
        limit: int | None = None,
    ) -> list[AppointmentReminderRow]:
        """
        Devuelve turnos CONFIRMED o PENDING en el rango horario indicado a los
        que todavia les falta el recordatorio de ``pending_column``.

        ``pending_column`` es obligatoria (v-diff de AUD2-B4-04, 2026-09-20):
        la consulta filtraba ``24h IS NULL OR 2h IS NULL``, asi que la ventana
        de la etapa de 24 h traia tambien los turnos que YA la habian
        recibido (a todos les falta la de 2 h), ordenados primero por
        ``starts_at``; con mas de ``limit`` turnos en las proximas 21 h los
        candidatos frescos quedaban al final y el tope los cortaba. Cada
        etapa pide SU columna y el tope corta sobre filas que hay que mandar.

        ``limit`` acota el lote por corrida (B4-02, 2026-09-17): el orden por
        ``starts_at`` hace que los mas proximos salgan primero y el resto
        espere al tick siguiente.

        ``FOR UPDATE OF appointments SKIP LOCKED`` (S-06, 2026-09-18, regla
        8): una corrida solapada saltea los turnos que otra tiene tomados en
        vez de recorrerlos o esperarlos. Se bloquea solo la fila del turno,
        no la tienda ni el cliente del JOIN. El lock dura hasta el primer
        commit de la sesion (``claim_reminder`` commitea por turno y etapa):
        la exclusion entre workers sigue siendo el reclamo ``UPDATE ... WHERE
        col IS NULL``; SKIP LOCKED achica el solapamiento, no lo reemplaza.

        Reaplica el contexto de tienda antes de leer: el reclamo anterior del
        lote dejo la sesion SIN transaccion (``claim_reminder``, F1-22).
        """
        if pending_column not in REMINDER_COLUMNS:
            raise ValueError(f"columna de recordatorio desconocida: {pending_column}")
        await _apply_tenant_context(self.db)
        pendiente = getattr(Appointment, pending_column).is_(None)
        query = (
            select(Appointment, Service, Staff, User, Store)
            .join(Service, Appointment.service_id == Service.id)
            .join(Staff, Appointment.staff_id == Staff.id)
            .join(User, Appointment.client_id == User.id)
            .join(Store, Appointment.store_id == Store.id)
            .where(
                Appointment.starts_at >= starts_after,
                Appointment.starts_at < starts_before,
                Appointment.status.in_(
                    [
                        AppointmentStatus.PENDING.value,
                        AppointmentStatus.PENDING_PAYMENT.value,
                        AppointmentStatus.CONFIRMED.value,
                    ]
                ),
                pendiente,
            )
            .order_by(Appointment.starts_at.asc())
            .with_for_update(of=Appointment, skip_locked=True)
        )
        if limit is not None:
            query = query.limit(limit)
        result = await self.db.execute(query)
        return [(row[0], row[1], row[2], row[3], row[4]) for row in result.all()]

    async def claim_reminder(
        self, appointment_id: str, column: str, sent_at: datetime
    ) -> bool:
        """Marca el recordatorio como enviado solo si nadie lo marco antes.

        ``UPDATE ... WHERE col IS NULL`` es atomico: con varios workers solo
        uno ve rowcount 1. Commitea por su cuenta (operacion tecnica atomica)
        para que el reclamo sea visible antes de mandar el mail.

        F1-22 (R3-05, 2026-09-24): el commit es el PLANO de ``AsyncSession``,
        no el de ``TenantSession``, que reaplica el contexto y con eso abre
        otra transaccion en el acto: la conexion quedaba "idle in transaction"
        durante todo el envio SMTP que viene despues (patron S-02 de
        ``payments/jobs.py``). La sesion sale de aca sin transaccion; el
        contexto se reaplica al entrar a la sentencia siguiente del lote.
        """
        await _apply_tenant_context(self.db)
        col = getattr(Appointment, column)
        result = await self.db.execute(
            update(Appointment)
            .where(Appointment.id == appointment_id, col.is_(None))
            .values({column: sent_at})
            .execution_options(synchronize_session=False)
        )
        await AsyncSession.commit(self.db)
        return int(getattr(result, "rowcount", 0) or 0) == 1

    async def schedule_reminder(
        self,
        appointment_id: str,
        column: str,
        scheduled_at: datetime,
        payload: dict[str, Any],
    ) -> bool:
        """Stage a reminder marker and outbox row in the caller's transaction."""
        if column not in REMINDER_COLUMNS:
            raise ValueError(f"columna de recordatorio desconocida: {column}")
        await _apply_tenant_context(self.db)
        result = await self.db.execute(
            update(Appointment)
            .where(
                Appointment.id == appointment_id,
                getattr(Appointment, column).is_(None),
            )
            .values({column: scheduled_at})
            .returning(Appointment.store_id)
            .execution_options(synchronize_session=False)
        )
        store_id = result.scalar_one_or_none()
        if store_id is None:
            return False
        self.db.add(
            OutboxMessage(
                store_id=store_id,
                event_type="email.send",
                payload=payload,
                delivery_status="pending",
            )
        )
        return True

    async def release_reminder(self, appointment_id: str, column: str) -> None:
        """Deshace el reclamo cuando el envio fallo, para reintentar despues.

        Mismo commit plano que ``claim_reminder`` (F1-22): entra reaplicando el
        contexto y sale sin transaccion abierta.
        """
        await _apply_tenant_context(self.db)
        await self.db.execute(
            update(Appointment)
            .where(Appointment.id == appointment_id)
            .values({column: None})
            .execution_options(synchronize_session=False)
        )
        await AsyncSession.commit(self.db)
