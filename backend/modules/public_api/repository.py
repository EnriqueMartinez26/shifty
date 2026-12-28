"""
Repositorio publico del turnero.

Responsabilidades:
- Resolucion de stores, servicios y staff para el portal de reservas.
- Identificacion del cliente por telefono.
- Consulta y autogestion publica de turnos.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from datetime import datetime, timedelta

from sqlalchemy import Select, and_, distinct, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, raiseload, selectinload
from sqlalchemy.sql.elements import ColumnElement

import ulid

from core.feature_flags import SUGGESTED_SLOTS_ONLY_FLAG, is_store_feature_enabled
from core.security import hash_password
from infrastructure.persistence.models.appointment import BOOKED_VIA_PANEL
from modules.appointments.model import Appointment, AppointmentStatus
from modules.auth.service import normalize_email
from modules.appointments.repository import (
    AppointmentRepository,
    active_block_overlap,
    appointment_overlap,
)
from modules.appointments.working_hours import staff_ids_working_range
from modules.legal.versions import AcceptedVersions
from modules.payments.model import PAYMENT_PROVIDER_MERCADOPAGO, PaymentGatewayConfig
from modules.payments.deposit_rules import ClientHistory
from modules.payments.repository import live_charge_provider_of, paid_appointment_of
from modules.payments.service import ACTIVE_APPOINTMENT_STATUSES
from modules.services.model import Service, ServiceAddon
from modules.services.selection import NO_EXTRA_SERVICES, ExtraServices
from modules.staff.model import Staff, StaffBlock, StaffServiceModel
from modules.stores.model import Store
from modules.users.model import User, UserRole
from modules.users.repository import phone_digits

# Los clientes creados en el booking publico NO inician sesion (login/reset les
# esta negado), asi que su hash de password nunca se verifica. Se computa UNA
# sola vez al importar y se reusa, en vez de correr bcrypt (sincrono, 12 rounds,
# ~250ms) en el event loop por cada alta anonima: era un vector de DoS. Sigue
# siendo un hash bcrypt valido, asi que un verify eventual devuelve False sin
# romper (no un formato invalido que lance excepcion).
_UNUSABLE_CLIENT_PASSWORD_HASH = hash_password(str(ulid.ULID()))


def technical_client_email(phone: str, store_id: str) -> str:
    """El email tecnico de quien reserva sin email: no es entregable
    (``is_deliverable_email``) y no recibe nada. En minusculas: el store_id es
    un ULID en mayusculas y la base exige el email normalizado
    (ck_users_email_lower, F1-12)."""
    return f"{phone}@store{store_id}.noreply".lower()


def _visible_en_el_portal() -> tuple[ColumnElement[bool], ColumnElement[bool]]:
    """Predicado de toda tienda que el portal publico resuelve.

    Activa y no interna: la tienda que solo aloja las cuentas SuperAdmin
    (``Store.is_internal``, la marca ``scripts/bootstrap_superadmin.py``) da el
    mismo 404 que una inexistente en todo ``/public``. Igualdades sobre
    columnas de la fila: bajo RLS son predicados leakproof (CLAUDE.md §3).
    """
    return Store.is_active == True, Store.is_internal == False


class StaffCannotPerformSelection(ValueError):
    """El profesional elegido no hace todos los servicios de la seleccion
    (solo con servicios extra: un servicio solo sigue con su 409)."""

    def __init__(self) -> None:
        super().__init__("El profesional no realiza todos los servicios elegidos")


@dataclass(frozen=True)
class ExtraServicesForBooking:
    """Los servicios extra de un alta: las entidades (para elegir quien los
    hace) y lo que el turno congela de ellos."""

    services: tuple[Service, ...] = ()
    quote: ExtraServices = NO_EXTRA_SERVICES


def _hacen_todos(services: Sequence[Service]) -> Select[tuple[str]]:
    """Ids de los profesionales asignados a TODOS estos servicios."""
    ids = [service.id for service in services]
    return (
        select(StaffServiceModel.staff_id)
        .where(StaffServiceModel.service_id.in_(ids))
        .group_by(StaffServiceModel.staff_id)
        .having(func.count(distinct(StaffServiceModel.service_id)) == len(ids))
    )


def _por_desempate(staff: Sequence[Staff]) -> list[Staff]:
    """El orden de desempate de "cualquier profesional": display_name y
    public_id."""
    return sorted(
        staff, key=lambda member: (member.display_name or "", member.public_id)
    )


@dataclass(frozen=True)
class StoreRef:
    """Columnas de una tienda activa que leen los endpoints publicos de lectura."""

    id: str
    min_booking_notice_hours: int
    buffer_minutes: int
    cancellation_hours: int
    # Prendido, el portal no ofrece "Ver todos" (``suggested_slots_only``).
    suggested_slots_only: bool = False


@dataclass(frozen=True)
class StoreShareMetadata:
    """Campos minimos que puede publicar el shell de enlaces compartidos."""

    id: str
    slug: str
    name: str
    description: str | None
    cover_url: str | None


class RangeRejection(str, Enum):
    """Por que un profesional no puede tomar un rango (``staff_can_take_range``)."""

    OUT_OF_SCHEDULE = "out_of_schedule"
    BLOCKED = "blocked"
    TAKEN = "taken"


class PublicRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_store_by_slug(
        self, slug: str
    ) -> tuple[Store, PaymentGatewayConfig | None] | None:
        """La tienda de la vitrina y su config de Mercado Pago, en la MISMA
        sentencia (LEFT JOIN): la vitrina informa hasta cuando se reserva un
        servicio con sena obligatoria (``deposit_far_limit_days``, decision de
        Mateo 2026-10-20) sin sumar una consulta."""
        row = (
            await self.db.execute(
                select(Store, PaymentGatewayConfig)
                .outerjoin(
                    PaymentGatewayConfig,
                    and_(
                        PaymentGatewayConfig.store_id == Store.id,
                        PaymentGatewayConfig.provider == PAYMENT_PROVIDER_MERCADOPAGO,
                    ),
                )
                .where(Store.slug == slug, *_visible_en_el_portal())
            )
        ).one_or_none()
        if row is None:
            return None
        return row[0], row[1]

    async def get_store_share_metadata_by_slug(
        self, slug: str
    ) -> StoreShareMetadata | None:
        """Lee solo los campos que necesita el preview HTML del enlace.

        ``description`` y ``cover_url`` viven dentro de ``theme_config``; no
        cargar la entidad completa evita traer horarios y otras relaciones del
        portal para una respuesta que solo contiene etiquetas sociales.
        """
        row = (
            await self.db.execute(
                select(Store.id, Store.slug, Store.name, Store.theme_config).where(
                    Store.slug == slug, *_visible_en_el_portal()
                )
            )
        ).one_or_none()
        if row is None:
            return None
        theme = row.theme_config if isinstance(row.theme_config, dict) else {}
        description = theme.get("description")
        cover_url = theme.get("cover_url")
        return StoreShareMetadata(
            id=str(row.id),
            slug=str(row.slug),
            name=str(row.name),
            description=description if isinstance(description, str) else None,
            cover_url=cover_url if isinstance(cover_url, str) else None,
        )

    async def get_store_ref_by_slug(self, slug: str) -> tuple[str, str, str] | None:
        """``(id, public_id, name)`` de una tienda activa por slug, en columnas.

        Para ``GET /public/stores/{slug}/ref`` (FF-16): ``select(Store)``
        arrastra los horarios comerciales (``lazy="selectin"``) que la
        referencia no usa.
        """
        row = (
            await self.db.execute(
                select(Store.id, Store.public_id, Store.name).where(
                    Store.slug == slug, *_visible_en_el_portal()
                )
            )
        ).one_or_none()
        if row is None:
            return None
        return str(row.id), str(row.public_id), str(row.name)

    async def get_store_by_public_id(self, public_id: str) -> Store | None:
        result = await self.db.execute(
            select(Store).where(Store.public_id == public_id, *_visible_en_el_portal())
        )
        return result.scalar_one_or_none()

    async def get_store_ref(self, public_id: str) -> StoreRef | None:
        """Id y reglas de agenda de una tienda activa, en columnas (F3-02/F3-09).

        Para los endpoints que no necesitan la entidad: ``select(Store)`` trae
        ademas sus horarios comerciales (``lazy="selectin"``), una consulta mas
        que ni la disponibilidad ni el historial usan.
        """
        row = (
            await self.db.execute(
                select(
                    Store.id,
                    Store.min_booking_notice_hours,
                    Store.buffer_minutes,
                    Store.cancellation_hours,
                    Store.feature_flags,
                ).where(Store.public_id == public_id, *_visible_en_el_portal())
            )
        ).one_or_none()
        if row is None:
            return None
        return StoreRef(
            id=row.id,
            min_booking_notice_hours=row.min_booking_notice_hours,
            buffer_minutes=row.buffer_minutes,
            cancellation_hours=row.cancellation_hours,
            suggested_slots_only=is_store_feature_enabled(
                row.feature_flags, SUGGESTED_SLOTS_ONLY_FLAG
            ),
        )

    async def get_store_by_id(self, store_id: str) -> Store | None:
        result = await self.db.execute(
            select(Store).where(Store.id == store_id, *_visible_en_el_portal())
        )
        return result.scalar_one_or_none()

    async def get_services_with_addons(
        self, store_id: str
    ) -> list[tuple[Service, list[ServiceAddon]]]:
        """Servicios activos que algun profesional activo de la tienda toma,
        cada uno con sus adicionales en orden de ``position``.

        Uno sin profesional salia en el portal y todas sus fechas decian "No
        hay turnos disponibles" (QA movil 2026-10-08). El panel los sigue
        listando con su aviso. EXISTS en la misma sentencia: sin consulta
        extra, y con ``store_id`` en el profesional (defensa en profundidad).

        Los adicionales (2026-10-14) vienen en la MISMA sentencia por un LEFT
        JOIN con ``store_id`` explicito (camino al indice
        ``ix_service_addons_store_service`` bajo RLS): ``/public/services`` es
        un endpoint caliente con presupuesto de sentencias
        (``test_pg_presupuesto_de_sentencias``). Cada servicio repite su fila
        por adicional (a lo sumo 20); el orden de alta lo hace estable.
        """
        someone_does_it = exists().where(
            StaffServiceModel.service_id == Service.id,
            StaffServiceModel.staff_id == Staff.id,
            Staff.store_id == store_id,
            Staff.is_active == True,
        )
        result = await self.db.execute(
            select(Service, ServiceAddon)
            .outerjoin(
                ServiceAddon,
                (ServiceAddon.service_id == Service.id)
                & (ServiceAddon.store_id == store_id),
            )
            .where(
                Service.store_id == store_id,
                Service.is_active == True,
                someone_does_it,
            )
            .order_by(Service.created_at, Service.id, ServiceAddon.position)
        )
        por_servicio: dict[str, tuple[Service, list[ServiceAddon]]] = {}
        for service, addon in result.tuples().all():
            _, addons = por_servicio.setdefault(service.id, (service, []))
            if addon is not None:
                addons.append(addon)
        return list(por_servicio.values())

    async def get_service_by_public_id(self, public_id: str) -> Service | None:
        result = await self.db.execute(
            select(Service)
            .join(Store, Service.store_id == Store.id)
            .where(
                Service.public_id == public_id,
                Service.is_active == True,
                *_visible_en_el_portal(),
            )
        )
        return result.scalar_one_or_none()

    async def get_services_by_public_ids(
        self, store_id: str, public_ids: Sequence[str]
    ) -> list[Service]:
        """Servicios activos de la tienda por ``public_id``, en UNA consulta
        (``in_()``, regla 12) y en el orden pedido. Un id que no es de la
        tienda, esta inactivo o no existe simplemente no vuelve: el llamador
        compara la cantidad (404 neutro)."""
        if not public_ids:
            return []
        result = await self.db.execute(
            select(Service).where(
                Service.public_id.in_(list(public_ids)),
                Service.store_id == store_id,
                Service.is_active == True,
            )
        )
        por_id = {service.public_id: service for service in result.scalars().all()}
        return [por_id[pid] for pid in public_ids if pid in por_id]

    async def get_staff(
        self, store_id: str, service_public_id: str | None = None
    ) -> list[Staff]:
        # El filtro de activos va en el JOIN de la carga, no re-asignando
        # `member.services`: asignar sobre una relacion `secondary` marca las
        # filas sobrantes de `staff_services` para DELETE, asi que una lectura
        # del portal borraba de verdad la asignacion del servicio desactivado
        # (y su `rating`) en el commit siguiente (AUD2-B6-02, 2026-09-20).
        # Sigue siendo una sola query extra, como el batch que reemplaza, y
        # conserva el filtro por `store_id` como defensa en profundidad.
        #
        # CUIDADO: la garantia depende de que nadie cargue la coleccion SIN
        # este filtro en el MISMO request. Con F3-01 `Staff.services` es
        # `lazy="raise"`, asi que el riesgo queda en un solo lugar: un
        # `selectinload(Staff.services)` explicito y sin `.and_()` sobre el
        # mismo `Staff`. El objeto del identity map se quedaria con los
        # servicios inactivos adentro y la proxima escritura de la request
        # volveria a marcarlos para DELETE. La disponibilidad ya no carga
        # entidades `Staff` (F3-02,
        # tests/integration/test_disponibilidad_no_carga_servicios_del_staff.py).
        result = await self.db.execute(
            select(Staff)
            .options(
                selectinload(
                    Staff.services.and_(
                        Service.is_active == True,
                        Service.store_id == store_id,
                    )
                )
            )
            .where(Staff.store_id == store_id, Staff.is_active == True)
        )
        staff_members = list(result.scalars().all())
        if service_public_id:
            staff_members = [
                member
                for member in staff_members
                if service_public_id in (member.service_ids or [])
            ]
        return staff_members

    async def get_or_create_client(
        self,
        store_id: str,
        phone: str,
        name: str,
        email: str | None,
    ) -> User:
        """Busca o crea el cliente de la tienda por telefono.

        El flujo publico NUNCA pisa el email ni el nombre de una ficha que ya
        existe. El telefono no prueba identidad: sin esa guarda, cualquiera que
        conociera un telefono se anotaba en la lista de espera con su propio
        email y desde ahi recibia los mails del cliente real (confirmaciones,
        recordatorios y sus datos de turno). 2026-09-10.

        Hasta el 2026-09-20 existia una excepcion (``adopt_contact``) para el
        telefono "verificado por OTP". Sintoma: el OTP prueba posesion del
        EMAIL y ``/public/otp/request`` es publico, asi que quien pedia el
        codigo elegia el buzon; pedirlo al email propio con el telefono de otro
        adoptaba su ficha. La excepcion se fue del todo: el mail de ESTA reserva
        sigue yendo al email que dejaron, pero no queda pegado al cliente.

        El email se normaliza a minusculas antes de buscar y antes de escribir
        (regla 16). Este es el camino que mas filas ``users`` crea y era el
        unico que lo guardaba crudo: la busqueda exacta no encontraba la fila
        escrita con otra capitalizacion y el INSERT chocaba contra el indice
        funcional ``uq_users_email_lower`` (AUD2-B3-04, 2026-09-20).

        PV-01 (2026-09-25, decision de Mateo): el email de un cliente es unico
        POR TIENDA (``uq_users_client_email_per_store``). El mismo email en
        otra tienda es otra ficha y la reserva entra; antes chocaba con la
        unicidad global y el 409 decia a cualquiera si ese email existia en
        Shifty. Dentro de la tienda, un telefono nuevo con el email de otro
        cliente sigue siendo 409 neutro: no se adopta la ficha por email.
        """
        client, _created = await self._get_or_create_client(
            store_id, phone, name, email, lock_existing=False
        )
        return client

    async def get_or_create_client_locked(
        self,
        store_id: str,
        phone: str,
        name: str,
        email: str | None,
    ) -> tuple[User, bool]:
        """``get_or_create_client`` de la reserva publica, con la ficha que ya
        existia LOCKEADA en la misma lectura; devuelve ``(cliente, creado)``.

        Tope por telefono del portal (paquete antiabuso, S2): sin el lock, N
        reservas simultaneas del mismo telefono contaban todas los mismos
        turnos previos y entraban todas. Con el lock, el conteo
        (``count_future_bookings``, otra sentencia y por eso con una foto
        nueva de la base) y el INSERT del turno quedan serializados por
        cliente hasta el commit del alta. Una ficha recien creada no se
        lockea: nadie mas la ve hasta el commit, y dos altas del mismo
        telefono nuevo las serializa ``uq_users_client_phone_per_store``.

        ``FOR NO KEY UPDATE`` (``key_share=True``) y no ``FOR UPDATE``: el
        INSERT de un turno toma ``FOR KEY SHARE`` sobre la ficha por la FK
        ``client_id``, y ``FOR UPDATE`` lo bloquearia. El panel lockea al
        profesional y despues inserta un turno de este cliente; con
        ``FOR UPDATE`` aca (cliente -> profesional) y el panel (profesional ->
        FK del cliente) se podian trabar. ``FOR NO KEY UPDATE`` no choca con
        ``FOR KEY SHARE``, asi que el orden que vale es cliente ->
        profesional, y ningun camino toma un profesional y despues un lock que
        choque sobre la ficha de un cliente (la anonimizacion lockea la ficha
        primero, como esto). En SQLite se ignora; la rafaga real vive en
        ``tests/postgres/test_pg_tope_por_telefono.py``.
        """
        return await self._get_or_create_client(
            store_id, phone, name, email, lock_existing=True
        )

    async def _get_or_create_client(
        self,
        store_id: str,
        phone: str,
        name: str,
        email: str | None,
        *,
        lock_existing: bool,
    ) -> tuple[User, bool]:
        # Dos clientes con el mismo telefono (alta vieja sin unicidad) rompian
        # con MultipleResultsFound -> 500. Se toma el mas reciente.
        consulta = (
            select(User)
            .where(
                User.phone == phone,
                User.store_id == store_id,
                User.role == UserRole.CLIENT,
            )
            .order_by(User.created_at.desc())
            .limit(1)
        )
        if lock_existing:
            consulta = consulta.with_for_update(key_share=True)
        result = await self.db.execute(consulta)
        existing = result.scalars().first()

        if existing:
            return existing, False
        return await self.create_client(store_id, phone, name, email), True

    async def create_client(
        self, store_id: str, phone: str, name: str, email: str | None
    ) -> User:
        """Ficha nueva, para quien ya busco y no encontro ninguna."""
        email = normalize_email(email) if email else None
        technical_email = email or technical_client_email(phone, store_id)
        new_client = User(
            email=technical_email,
            hashed_password=_UNUSABLE_CLIENT_PASSWORD_HASH,
            full_name=name,
            phone=phone,
            role=UserRole.CLIENT,
            store_id=store_id,
        )
        self.db.add(new_client)
        await self.db.flush()
        return new_client

    async def count_future_bookings(
        self, store_id: str, client_id: str, now: datetime
    ) -> int:
        """Turnos futuros activos del cliente en la tienda (tope del portal).

        Todos, los cargue quien los cargue (portal, panel, lista de espera),
        en un estado activo y con inicio despues de ``now``. Se llama con la
        ficha ya lockeada (``get_or_create_client_locked``).
        """
        total = await self.db.scalar(
            select(func.count())
            .select_from(Appointment)
            .where(
                Appointment.store_id == store_id,
                Appointment.client_id == client_id,
                Appointment.status.in_(list(ACTIVE_APPOINTMENT_STATUSES)),
                Appointment.starts_at > now,
            )
        )
        return int(total or 0)

    async def staff_can_take_range(
        self,
        staff_id: str,
        starts_at: datetime,
        ends_at: datetime,
        *,
        store_id: str,
        buffer_minutes: int,
        exclude_appointment_id: str | None = None,
        require_schedule: bool = True,
    ) -> RangeRejection | None:
        """Este profesional, puede tomar este rango? ``None`` si puede.

        Unica respuesta para el alta y para la reprogramacion del cliente
        (B1-19): antes el router tenia su propia copia (dos metodos privados
        de aca, un lock y una consulta de choque a mano) y las dos divergieron
        (B1-05 orden del lock, B1-07 buffer). Si devuelve ``None`` el
        profesional queda lockeado hasta el commit.

        La jornada es el horario EFECTIVO (``working_hours``): sin franjas
        propias, la del local (D-20260929-01/02). ``store_id`` es la tienda
        del profesional, de donde sale ese respaldo.

        ``require_schedule=False``: el admin carga desde el panel un turno
        fuera de la jornada del profesional (FF-04). Bloqueos, choques y
        buffer siguen valiendo.
        """
        if require_schedule and staff_id not in await staff_ids_working_range(
            self.db, store_id, [staff_id], starts_at, ends_at
        ):
            return RangeRejection.OUT_OF_SCHEDULE
        return await self._lock_and_recheck(
            staff_id,
            starts_at,
            ends_at,
            buffer_minutes=buffer_minutes,
            exclude_appointment_id=exclude_appointment_id,
        )

    async def _lock_and_recheck(
        self,
        staff_id: str,
        starts_at: datetime,
        ends_at: datetime,
        *,
        buffer_minutes: int,
        exclude_appointment_id: str | None = None,
    ) -> RangeRejection | None:
        """Lock del profesional y, BAJO el lock, bloqueo y choque (regla 4).

        El lock va antes de la lectura que decide: leer el bloqueo sin el lock
        dejaba colar una reserva dentro de un bloqueo recien creado (carrera
        reproducida en tests/postgres/test_pg_bloqueos.py). El lock y las dos
        lecturas son las del panel (``AppointmentRepository.lock_and_read_range``,
        S-07); aca solo se traducen a ``RangeRejection``.
        """
        block, conflict = await AppointmentRepository(self.db).lock_and_read_range(
            staff_id,
            starts_at,
            ends_at,
            buffer_minutes=max(0, buffer_minutes),
            exclude_appointment_id=exclude_appointment_id,
        )
        # Mismo orden de prioridad que el panel: el bloqueo gana al choque.
        if block is not None:
            return RangeRejection.BLOCKED
        if conflict is not None:
            return RangeRejection.TAKEN
        return None

    async def _staff_ids_with_overlapping_block(
        self,
        store_id: str,
        staff_ids: list[str],
        starts_at: datetime,
        ends_at: datetime,
    ) -> set[str]:
        """Profesionales (de ``staff_ids``) con un bloqueo activo que solapa. Una consulta.

        Lectura en lote SIN lock que solo descarta candidatos (B1-13); la
        decision bajo lock es ``lock_and_read_range`` (S-07).

        Pregunta de existencia, no de unicidad: dos bloqueos solapados del
        mismo profesional (el alta lo permite) hacian que scalar_one_or_none
        levantara MultipleResultsFound y la reserva saliera 500 (B1-02).
        """
        if not staff_ids:
            return set()
        blocks_result = await self.db.execute(
            select(StaffBlock.staff_id)
            .where(
                StaffBlock.staff_id.in_(staff_ids),
                active_block_overlap(store_id, starts_at, ends_at),
            )
            .distinct()
        )
        return set(blocks_result.scalars().all())

    async def _staff_ids_with_conflicting_appointment(
        self,
        store_id: str,
        staff_ids: list[str],
        starts_at: datetime,
        ends_at: datetime,
        buffer_minutes: int,
    ) -> set[str]:
        """Profesionales (de ``staff_ids``) con un turno activo que choca. Una consulta.

        Solo la lectura en lote SIN lock que DESCARTA candidatos del alta
        (B1-13); la decision bajo lock es ``lock_and_read_range`` (S-07). Mismo
        criterio: estados activos y el turno vecino ensanchado por el buffer.
        """
        if not staff_ids:
            return set()
        buffer = timedelta(minutes=max(0, buffer_minutes))
        conflict_res = await self.db.execute(
            select(Appointment.staff_id)
            .where(
                Appointment.staff_id.in_(staff_ids),
                Appointment.status.in_(
                    [
                        AppointmentStatus.PENDING.value,
                        AppointmentStatus.PENDING_PAYMENT.value,
                        AppointmentStatus.CONFIRMED.value,
                    ]
                ),
                appointment_overlap(store_id, starts_at - buffer, ends_at + buffer),
            )
            .distinct()
        )
        return set(conflict_res.scalars().all())

    async def _pick_staff_for_slot(
        self,
        store_id: str,
        candidates: list[Staff],
        starts_at: datetime,
        ends_at: datetime,
        buffer_minutes: int,
        *,
        require_schedule: bool = True,
    ) -> Staff | None:
        """Primer candidato (en el orden dado) que puede tomar el rango, ya lockeado.

        Horarios, bloqueos y choques de TODOS los candidatos se leen en lote
        (regla 12, B1-13): antes eran hasta 4 consultas y un ``FOR UPDATE``
        por candidato, y los locks de los descartados quedaban tomados hasta
        el commit. La lectura en lote solo DESCARTA: el elegido se lockea y
        bajo el lock se releen bloqueo y choque (regla 4), porque entre la
        lectura y el lock otra transaccion pudo ocuparlo. El bucle solo da
        mas de una vuelta cuando eso pasa.

        Orden de los locks (S-11): aca se lockea de a uno y en el orden de
        desempate (display_name, public_id), no por id como el alta de
        bloqueos (``lock_staff_rows``). En el camino normal se toma UN solo
        lock y no puede haber ciclo. Un segundo lock solo aparece si el
        elegido fallo la relectura bajo lock; en ese caso, y solo si a la vez
        un cierre de tienda tiene tomado al segundo y espera al primero,
        Postgres detecta el deadlock y aborta una de las dos transacciones.
        No se unifica el orden porque lockear por id cambiaria a quien se le
        asigna el turno o volveria a lockear a todos los candidatos (B1-13).
        """
        ids = [member.id for member in candidates]
        # Sin exigir jornada (alta del panel con ``allow_outside_schedule``,
        # FF-04) todos los candidatos "atienden"; el resto no cambia.
        # Horario efectivo (D-20260929-01/02): sin franjas, el del local.
        with_schedule = (
            await staff_ids_working_range(self.db, store_id, ids, starts_at, ends_at)
            if require_schedule
            else set(ids)
        )
        ids = [staff_id for staff_id in ids if staff_id in with_schedule]
        # Con un solo candidato (profesional elegido por el cliente) el
        # descarte previo no ahorra nada: decide directo la relectura.
        taken: set[str] = set()
        if len(ids) > 1:
            taken = await self._staff_ids_with_overlapping_block(
                store_id, ids, starts_at, ends_at
            )
            taken |= await self._staff_ids_with_conflicting_appointment(
                store_id, ids, starts_at, ends_at, buffer_minutes
            )
        for staff in candidates:
            if staff.id not in with_schedule or staff.id in taken:
                continue
            # El horario ya se leyo en lote: decide la relectura bajo lock,
            # la misma que usa staff_can_take_range (B1-19).
            if await self._lock_and_recheck(
                staff.id, starts_at, ends_at, buffer_minutes=buffer_minutes
            ):
                continue
            return staff
        return None

    async def pick_staff_for_range(
        self,
        store_id: str,
        candidates: list[Staff],
        starts_at: datetime,
        ends_at: datetime,
        *,
        buffer_minutes: int,
        require_schedule: bool = True,
    ) -> Staff | None:
        """El alta con "cualquier profesional" del panel (FF-04): mismo camino
        que el portal (lectura en lote, lock del elegido y relectura bajo el
        lock, regla 4)."""
        return await self._pick_staff_for_slot(
            store_id,
            candidates,
            starts_at,
            ends_at,
            buffer_minutes,
            require_schedule=require_schedule,
        )

    async def qualified_staff(
        self,
        store_id: str,
        service: Service,
        extra_services: Sequence[Service] = (),
    ) -> list[Staff]:
        """Profesionales activos de la tienda que hacen el servicio, en el orden
        de desempate (display_name, public_id). Una consulta (F3-03).

        Con ``extra_services`` (varios servicios en un turno, decision de
        Mateo 2026-10-16), los que hacen TODOS: ``IN`` sobre los servicios y
        ``HAVING count(DISTINCT service_id) = n`` en una subconsulta de la
        misma sentencia. Sin extras, la consulta de siempre."""
        if extra_services:
            result = await self.db.execute(
                select(Staff)
                .where(
                    Staff.id.in_(_hacen_todos([service, *extra_services])),
                    Staff.store_id == store_id,
                    Staff.is_active == True,
                )
                .options(raiseload(Staff.services), raiseload(Staff.schedules))
            )
            return _por_desempate(result.scalars().all())
        result = await self.db.execute(
            select(Staff)
            .join(StaffServiceModel, StaffServiceModel.staff_id == Staff.id)
            .where(
                StaffServiceModel.service_id == service.id,
                Staff.store_id == store_id,
                Staff.is_active == True,
            )
            .options(raiseload(Staff.services), raiseload(Staff.schedules))
        )
        return sorted(
            result.scalars().all(),
            key=lambda member: (member.display_name or "", member.public_id),
        )

    async def _candidates(
        self,
        store_id: str,
        service: Service,
        staff_public_id: str | None,
        extra_services: Sequence[Service] = (),
    ) -> list[Staff]:
        """Profesionales que pueden tomar el turno, en el orden de desempate.

        Con profesional elegido, solo ese (si hace el servicio); con "cualquier
        profesional", todos los que lo hacen por display_name y public_id.

        Una consulta (F3-03): JOIN sobre ``staff_services`` por el servicio ya
        resuelto (activo y de la tienda) y sin cargar colecciones. Antes era
        ``get_staff``: todos los profesionales de la tienda con sus servicios
        y, en cascada, sus horarios, que ``_pick_staff_for_slot`` volvia a leer
        para el dia del turno. ``raiseload``: nada de esta request escribe ni
        lee esas colecciones (AUD2-B6-02), y un acceso levanta en vez de
        consultar.
        """
        qualified_staff = await self.qualified_staff(store_id, service, extra_services)
        if staff_public_id:
            candidates = [
                member
                for member in qualified_staff
                if member.public_id == staff_public_id
            ]
            if not candidates and extra_services:
                # Varios servicios: 422 propio en el llamador, no el 409 de un
                # horario ocupado (revision de #195).
                raise StaffCannotPerformSelection()
            if not candidates:
                raise ValueError("El profesional no realiza el servicio seleccionado")
        else:
            candidates = qualified_staff
        if not candidates:
            raise ValueError("No hay profesionales disponibles para este servicio")
        return candidates

    async def create_appointment(
        self,
        store_id: str,
        service_public_id: str,
        staff_public_id: str | None,
        starts_at: datetime,
        client: User,
        notes: str | None,
        intake_answers: dict[str, str] | None,
        idempotency_key: str,
        initial_status: str = AppointmentStatus.PENDING.value,
        buffer_minutes: int = 0,
        price_amount: Decimal | None = None,
        client_email: str | None = None,
        *,
        service: Service | None = None,
        expires_at: datetime | None = None,
        terms_accepted_at: datetime | None = None,
        accepted_versions: AcceptedVersions | None = None,
        addons_amount: Decimal = Decimal("0.00"),
        addons_snapshot: list[dict[str, str | int]] | None = None,
        extra_services: ExtraServicesForBooking | None = None,
        booked_via: str = BOOKED_VIA_PANEL,
    ) -> tuple[Appointment, Service, Staff]:
        """Alta del turno: lock del profesional, relectura bajo lock e INSERT.

        ``service``: el servicio que el llamador ya resolvio (F3-03, la reserva
        publica lo leia dos veces). Se valida contra la tienda, el public_id y
        que siga activo; sin el, se lee aca. ``expires_at`` y
        ``terms_accepted_at`` van en el INSERT (antes un UPDATE aparte), igual
        que los adicionales y los servicios extra congelados (2026-10-16: el
        turno dura la suma; ``price_amount`` ya los incluye).
        """
        service = await self._service_for_booking(store_id, service_public_id, service)
        extras = extra_services or ExtraServicesForBooking()
        duration = service.duration_minutes + extras.quote.duration_minutes
        ends_at = starts_at + timedelta(minutes=duration)
        selected_staff = await self._staff_for_booking(
            store_id, service, extras.services, staff_public_id,
            (starts_at, ends_at), buffer_minutes,
        )  # fmt: skip

        new_appointment = Appointment(
            store_id=store_id,
            staff_id=selected_staff.id,
            service_id=service.id,
            client_id=client.id,
            starts_at=starts_at,
            ends_at=ends_at,
            duration_minutes=duration,
            client_name=client.full_name or client.email,
            # Snapshot del contacto de ESTA reserva: el mail de esta reserva
            # va al email que dejaron ahora, sin pisar el del cliente.
            client_email=client_email or client.email,
            client_phone=client.phone,
            notes=notes,
            intake_answers=intake_answers or {},
            idempotency_key=idempotency_key,
            status=initial_status,
            # Precio congelado al reservar (el panel ya lo hacia): un cobro
            # manual posterior no debe usar el precio de lista de hoy.
            price_amount=(
                price_amount
                if price_amount is not None
                else Decimal(str(service.price or 0))
            ),
            addons_amount=addons_amount,
            addons_snapshot=addons_snapshot,
            extra_services_amount=extras.quote.amount,
            extra_services_snapshot=extras.quote.snapshot(),
            expires_at=expires_at,
            terms_accepted_at=terms_accepted_at,
            # Origen de la reserva (antiabuso, S5): el portal pasa "portal"; la
            # lista de espera del lado de la tienda queda en "panel".
            booked_via=booked_via,
            terms_version=(accepted_versions or AcceptedVersions()).terms_version,
            privacy_version=(accepted_versions or AcceptedVersions()).privacy_version,
        )
        self.db.add(new_appointment)
        await self.db.flush()
        await self.db.refresh(new_appointment)

        return new_appointment, service, selected_staff

    async def _staff_for_booking(
        self,
        store_id: str,
        service: Service,
        extra_services: Sequence[Service],
        staff_public_id: str | None,
        rango: tuple[datetime, datetime],
        buffer_minutes: int,
    ) -> Staff:
        """Quien toma el turno, ya lockeado: el primer candidato que hace el
        servicio (y los extras) y tiene libre el rango. ``ValueError`` (409 en
        el llamador) si no hay ninguno."""
        candidates = await self._candidates(
            store_id, service, staff_public_id, extra_services
        )
        selected_staff = await self._pick_staff_for_slot(
            store_id, candidates, rango[0], rango[1], buffer_minutes
        )
        if not selected_staff:
            if staff_public_id:
                raise ValueError("El horario ya esta ocupado. Por favor elegi otro.")
            raise ValueError("No hay profesionales disponibles para ese horario")
        return selected_staff

    async def _service_for_booking(
        self, store_id: str, service_public_id: str, service: Service | None
    ) -> Service:
        if service is not None:
            if (
                service.store_id != store_id
                or service.public_id != service_public_id
                or not service.is_active
            ):
                raise ValueError("Servicio no encontrado")
            return service
        svc_res = await self.db.execute(
            select(Service).where(
                Service.public_id == service_public_id,
                Service.store_id == store_id,
                Service.is_active == True,
            )
        )
        found = svc_res.scalar_one_or_none()
        if not found:
            raise ValueError("Servicio no encontrado")
        return found

    async def get_client_history(self, store_id: str, phone: str) -> ClientHistory:
        """Resumen del cliente en la tienda en UNA consulta agregada, antes del
        lock. Cliente nuevo: historial vacio sin crear el usuario todavia."""
        rows = await self.db.execute(
            select(Appointment.status, func.count())
            .join(User, Appointment.client_id == User.id)
            .where(
                Appointment.store_id == store_id,
                User.store_id == store_id,
                User.phone == phone,
                User.role == UserRole.CLIENT,
                Appointment.status.in_(
                    [
                        AppointmentStatus.COMPLETED.value,
                        AppointmentStatus.ABSENT.value,
                        AppointmentStatus.CANCELLED.value,
                    ]
                ),
            )
            .group_by(Appointment.status)
        )
        conteo = {str(estado): int(total) for estado, total in rows.all()}
        return ClientHistory(
            completed=conteo.get(AppointmentStatus.COMPLETED.value, 0),
            absent=conteo.get(AppointmentStatus.ABSENT.value, 0),
            cancelled=conteo.get(AppointmentStatus.CANCELLED.value, 0),
        )

    async def paid_appointment_ids(self, appointment_ids: list[str]) -> set[str]:
        """De estos turnos, los pagados (``paid_appointment_of``). Una consulta.

        Un turno pagado no se reprograma desde el cliente
        (``client_reschedule_denial``). La usa la accion; el historial lo
        resuelve en su propio SELECT (``get_client_appointments``).
        """
        if not appointment_ids:
            return set()
        res = await self.db.execute(
            select(Appointment.id).where(
                Appointment.id.in_(appointment_ids),
                paid_appointment_of(Appointment.id, Appointment.store_id),
            )
        )
        return {str(appointment_id) for appointment_id in res.scalars().all()}

    async def get_client_by_phone(self, store_id: str, phone: str) -> User | None:
        result = await self.db.execute(
            select(User)
            .where(
                User.phone == phone,
                User.store_id == store_id,
                User.role == UserRole.CLIENT,
            )
            .order_by(User.created_at.desc())
            .limit(1)
        )
        return result.scalars().first()

    async def get_client_by_id(self, store_id: str, client_id: str) -> User | None:
        result = await self.db.execute(
            select(User).where(
                User.id == client_id,
                User.store_id == store_id,
                User.role == UserRole.CLIENT,
            )
        )
        return result.scalar_one_or_none()

    async def clients_with_phone_digits(self, store_id: str, phone: str) -> list[User]:
        """Fichas cuyo telefono guardado tiene esos digitos, primero la que lo
        guarda igual (a lo sumo 2: alcanza para saber si hay una o es ambiguo).

        SOLO para el panel. El portal y el OTP buscan por igualdad exacta:
        sumar esto a uno solo de esos caminos dejaria que un codigo mandado a
        otra casilla abra los turnos del cliente real.
        """
        result = await self.db.execute(
            select(User)
            .where(
                User.store_id == store_id,
                User.role == UserRole.CLIENT,
                phone_digits(User.phone) == phone,
            )
            .order_by((User.phone == phone).desc(), User.id)
            .limit(2)
        )
        return list(result.scalars().all())

    async def get_client_appointments(
        self, client_id: str, store_id: str, *, limit: int
    ) -> list[tuple[Appointment, bool, str | None]]:
        """Los ``limit`` turnos mas recientes del cliente, con servicio y profesional,
        si cada uno tiene un pago acreditado (para ``can_reschedule``) y el
        proveedor de su cobro vivo (para ``can_cancel`` y ``can_reschedule``,
        D1; una sena por WhatsApp no frena al cliente).

        El pago acreditado y el cobro vivo van en el MISMO SELECT, correlacionados
        por ``uq_payments_store_appointment`` (store_id, appointment_id): una
        consulta aparte sumaba una sentencia al historial (techo de
        ``test_historial_del_cliente_con_limite``). El del cobro vivo es
        ``live_charge_provider_of``, la misma condicion que la accion.

        Un solo SELECT con JOIN (F3-09, R1-09): antes eran ``selectinload`` de
        servicio y profesional, y el profesional arrastraba en cascada sus
        ``services`` y ``schedules`` (``lazy="selectin"``), que la respuesta no
        usa. ``raiseload`` las deja SIN cargar (no vacias): nada que el flush
        pueda tomar por una coleccion modificada (AUD2-B6-02), y un acceso
        accidental levanta en vez de volver a consultar.
        """
        pagado = paid_appointment_of(Appointment.id, Appointment.store_id).label("paid")
        cobro_vivo = live_charge_provider_of(
            Appointment.id, Appointment.store_id
        ).label("live_charge_provider")
        result = await self.db.execute(
            select(Appointment, pagado, cobro_vivo)
            .where(Appointment.client_id == client_id, Appointment.store_id == store_id)
            .options(
                joinedload(Appointment.service),
                joinedload(Appointment.staff).options(
                    raiseload(Staff.services), raiseload(Staff.schedules)
                ),
            )
            .order_by(Appointment.starts_at.desc(), Appointment.id.desc())
            .limit(limit)
        )
        return [
            (appointment, bool(paid), None if vivo is None else str(vivo))
            for appointment, paid, vivo in result.all()
        ]
