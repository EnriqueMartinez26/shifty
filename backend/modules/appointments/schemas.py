from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Annotated, Dict, List, Literal, Optional

from pydantic import (
    BaseModel,
    EmailStr,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from core.utils import MAX_BOOKING_AHEAD
from core.validation import (
    PUBLIC_ID_PATTERN,
    normalize_client_phone,
    reject_control_chars,
    reject_payload_control_chars,
)
from modules.appointments.model import AppointmentStatus


# ---------------------------------------------------------------------------
# Crear turno
# ---------------------------------------------------------------------------


# Tope hacia adelante de las altas y reprogramaciones del panel: sin el, un
# 9999-12-31 salia 500 (``starts_at + duracion`` desborda). Dos anios: corta
# lo absurdo sin quitar altas lejanas que hoy se aceptan.
PANEL_SELF_BOOKING_MAX_AHEAD = MAX_BOOKING_AHEAD


class AppointmentCreate(BaseModel):
    """Alta desde el panel. Dos formas, segun venga o no el cliente:

    - Sin ``client_phone`` (la de siempre): auto-turno a nombre de quien
      llama; ``staff_id`` obligatorio y ``starts_at`` en el futuro.
    - Con ``client_name`` + ``client_phone`` (FF-04, 2026-09-24, aditivo): turno
      para ese cliente de la tienda. ``staff_id`` opcional (se elige uno que
      atienda), ``starts_at`` desde hace 2 anios (la tienda puede cargar un
      horario que ya paso: decision de Mateo, 2026-09-25) hasta dentro de 2
      anios, ``allow_outside_schedule`` solo para el admin.
    """

    service_id: str = Field(..., min_length=1, max_length=64, pattern=PUBLIC_ID_PATTERN)
    staff_id: Optional[str] = Field(
        default=None, min_length=1, max_length=64, pattern=PUBLIC_ID_PATTERN
    )
    starts_at: datetime
    notes: Optional[str] = Field(None, max_length=1000)
    idempotency_key: str = Field(..., min_length=10, max_length=128)
    client_name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    client_phone: Optional[str] = Field(default=None, min_length=6, max_length=30)
    client_email: Optional[EmailStr] = Field(default=None, max_length=255)
    # Ficha elegida en el panel; manda sobre ``client_phone``. Solo el admin.
    client_id: Optional[str] = Field(
        default=None, min_length=1, max_length=64, pattern=PUBLIC_ID_PATTERN
    )
    allow_outside_schedule: bool = False

    @property
    def for_client(self) -> bool:
        return self.client_phone is not None

    @field_validator("client_phone")
    @classmethod
    def phone_must_be_numeric(cls, value: Optional[str]) -> Optional[str]:
        return None if value is None else normalize_client_phone(value)

    @model_validator(mode="after")
    def client_fields_go_together(self) -> "AppointmentCreate":
        if self.for_client:
            if self.client_name is None:
                raise ValueError("Falta el nombre del cliente.")
            return self
        if (
            self.client_name is not None
            or self.client_email is not None
            or self.client_id is not None
            or self.allow_outside_schedule
        ):
            raise ValueError("Falta el telefono del cliente.")
        if self.staff_id is None:
            raise ValueError("Falta el profesional.")
        return self

    @model_validator(mode="after")
    def starts_at_must_be_future(self) -> "AppointmentCreate":
        from core.utils import now_utc

        val = self.starts_at
        if val.tzinfo is None:
            val = val.replace(tzinfo=timezone.utc)
        if self.for_client:
            # La TIENDA puede cargar un horario que ya paso (un walk-in que se
            # registra despues): solo el piso contra el desborde.
            if val < now_utc() - MAX_BOOKING_AHEAD:
                raise ValueError("La fecha esta fuera del rango de reservas.")
        elif val <= now_utc():
            raise ValueError("No se puede agendar un turno en el pasado.")
        if not self._within_horizon(val):
            raise ValueError("La fecha esta fuera del rango de reservas.")
        return self

    def _within_horizon(self, val: datetime) -> bool:
        """Las dos formas, hasta 2 anios (``MAX_BOOKING_AHEAD``): el "Nuevo
        turno" del panel reserva por ``POST /appointments/`` (el alta para un
        cliente) con fecha libre; los 120 dias son del cliente final en el
        portal, no de la tienda."""
        from core.utils import within_max_ahead

        return within_max_ahead(val, MAX_BOOKING_AHEAD)

    @model_validator(mode="after")
    def reject_control_chars_in_notes(self) -> "AppointmentCreate":
        self.notes = reject_payload_control_chars(self.notes)
        self.client_name = reject_payload_control_chars(self.client_name)
        return self


# ---------------------------------------------------------------------------
# Respuesta de turno (enriquecida con nuevos campos de la spec)
# ---------------------------------------------------------------------------


class AppointmentResponse(BaseModel):
    public_id: str
    service_id: str
    staff_id: str
    starts_at: datetime
    ends_at: datetime
    status: AppointmentStatus
    notes: Optional[str] = None
    # Nota interna: ``None`` para quien no puede verla (``internal_notes_for``).
    notes_staff: Optional[str] = None
    intake_answers: Dict[str, str] = Field(default_factory=dict)
    cancelled_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class AppointmentAddonItem(BaseModel):
    """Un adicional del turno en la agenda: que y cuantos."""

    name: str
    quantity: int


class AppointmentExtraServiceItem(BaseModel):
    """Un servicio extra congelado del turno (2026-10-16)."""

    public_id: str
    name: str
    duration_minutes: int


class AppointmentListItem(BaseModel):
    public_id: str
    service_id: str
    service_name: str
    staff_id: str
    # El repo joinea Staff pero el DTO nunca exponia el nombre: la agenda del dia
    # mostraba al cliente sin indicar el profesional (search si lo traia).
    staff_name: str
    client_name: str
    # Solo para administradores (dato personal); el resto del personal recibe
    # nulo. Sirve para el boton "mandar por WhatsApp" de la agenda.
    client_phone: Optional[str] = None
    starts_at: datetime
    ends_at: datetime
    status: AppointmentStatus
    notes: Optional[str] = None
    notes_staff: Optional[str] = None
    intake_answers: Dict[str, str] = Field(default_factory=dict)
    # Aditivo (2026-10-14): los adicionales congelados del turno, sin importes
    # (la recepcion ve la agenda y no opera cobros).
    addons: List[AppointmentAddonItem] = Field(default_factory=list)
    # Aditivos (2026-10-16): los servicios extra del turno y la etiqueta de
    # todos ("Corte + Barba"; el nombre solo sin extras).
    extra_services: List[AppointmentExtraServiceItem] = Field(default_factory=list)
    services_label: str = ""


# ---------------------------------------------------------------------------
# Actualizar notas del profesional
# ---------------------------------------------------------------------------


class AppointmentNotesStaffUpdate(BaseModel):
    """Permite al staff agregar o editar sus notas sobre el turno."""

    notes_staff: str = Field(..., max_length=1000)

    @model_validator(mode="after")
    def reject_control_chars_in_notes(self) -> "AppointmentNotesStaffUpdate":
        self.notes_staff = reject_payload_control_chars(self.notes_staff)
        return self


# ---------------------------------------------------------------------------
# Reprogramar turno
# ---------------------------------------------------------------------------


class AppointmentReschedule(BaseModel):
    """Body para reprogramar un turno a una nueva fecha/hora."""

    new_starts_at: datetime
    idempotency_key: str = Field(..., min_length=10, max_length=128)
    # D-20260929-04 (aditivo): mover fuera de la jornada del profesional, solo
    # el admin y explicito (mismo nombre que en el alta del panel). Sin el,
    # fuera de horario es 409 OUT_OF_SCHEDULE; con el y sin ser admin, 403.
    allow_outside_schedule: bool = False

    @model_validator(mode="after")
    def new_date_within_range(self) -> "AppointmentReschedule":
        """Entre hace 2 anios y dentro de 2 anios.

        Decision de Mateo (2026-09-25): la TIENDA puede reservar un horario
        que ya paso, asi que tambien puede corregir un walk-in mal cargado
        moviendolo a la hora real. Solo quedan las cotas contra el desborde:
        sin ellas 9999-12-31 desbordaba ``new_starts_at + duracion`` (500).
        El cliente reprograma por el portal, que sigue exigiendo el futuro.
        """
        from core.utils import now_utc, within_max_ahead

        val = self.new_starts_at
        if val.tzinfo is None:
            val = val.replace(tzinfo=timezone.utc)
        if val < now_utc() - MAX_BOOKING_AHEAD or not within_max_ahead(
            val, PANEL_SELF_BOOKING_MAX_AHEAD
        ):
            raise ValueError("La fecha esta fuera del rango de reservas.")
        return self


# ---------------------------------------------------------------------------
# Filtros de búsqueda avanzada
# ---------------------------------------------------------------------------


class AppointmentFilterParams(BaseModel):
    """
    Filtros dinámicos: solo se aplican los que estén presentes.
    """

    client_name: Optional[str] = Field(None, max_length=100)
    staff_id: Optional[str] = Field(None, max_length=64, pattern=PUBLIC_ID_PATTERN)
    service_id: Optional[str] = Field(None, max_length=64, pattern=PUBLIC_ID_PATTERN)
    statuses: Optional[List[str]] = Field(None, max_length=10)
    from_date: Optional[date] = None
    to_date: Optional[date] = None
    page: int = Field(default=1, ge=1, le=10_000)
    page_size: int = Field(default=20, ge=1, le=100)
    # Solo senas pendientes, por vencimiento (issue #405).
    pending_deposits: bool = False


class AppointmentRemainderPayment(BaseModel):
    """El resto vivo de un turno, pagado aparte de su cobro (D-20261008-01)."""

    amount: Decimal
    method: Optional[str] = None
    created_at: datetime


class AppointmentSearchResult(BaseModel):
    """Respuesta enriquecida con nombres resueltos para la UI."""

    public_id: str
    starts_at: datetime
    ends_at: datetime
    status: AppointmentStatus
    notes: Optional[str] = None
    notes_staff: Optional[str] = None
    intake_answers: Dict[str, str] = Field(default_factory=dict)
    cancelled_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    service_name: str
    service_id: str
    # Aditivos (2026-10-16): servicios extra y etiqueta del turno.
    extra_services: List[AppointmentExtraServiceItem] = Field(default_factory=list)
    services_label: str = ""
    staff_name: str
    staff_id: str
    client_name: str
    client_id: str
    client_phone: Optional[str] = None
    # Aditivo (propuesta por Mateo, 2026-10-16): el turno tiene un email
    # entregable (no el tecnico ``.noreply`` de una reserva sin email). Sin el,
    # el cliente no recibe ningun aviso y la agenda, al cancelar, sugiere
    # avisarle por WhatsApp. Un booleano, no el email: no expone el dato.
    client_has_email: bool = False
    # Aditivo (2026-10-08, decision de Mateo): Cobros precarga el importe y
    # muestra lo pagado. ``price_amount`` es el precio congelado del turno;
    # ``payment_*`` es su cobro (``None`` si no tiene).
    price_amount: Optional[Decimal] = None
    payment_status: Optional[str] = None
    payment_amount: Optional[Decimal] = None
    # Aditivo (D-20261008-01, saldo restante por turno): el saldo que falta
    # cobrar (calculado en SQL) y el resto ya registrado aparte del cobro.
    remaining_amount: Optional[Decimal] = None
    remainder_payment: Optional[AppointmentRemainderPayment] = None
    # Aditivo (2026-10-14): la parte de ``price_amount`` que son adicionales.
    # Mismo criterio que el precio: solo para quien opera cobros.
    addons_amount: Optional[Decimal] = None
    # Aditivos (issue #405): la sena de la que depende el turno, por donde se
    # paga y hasta cuando se retiene (el plazo guardado, puede haber pasado).
    # ``None`` los tres para quien no opera cobros.
    deposit_pending: Optional[bool] = None
    deposit_channel: Optional[Literal["mercadopago", "whatsapp"]] = None
    deposit_expires_at: Optional[datetime] = None


class AppointmentSearchResponse(BaseModel):
    # ``None`` solo si el llamador pidio ``include_total=false`` (F3-06).
    total: Optional[int]
    page: int
    page_size: int
    results: List[AppointmentSearchResult]
    # Cursor opaco de la pagina siguiente (``after``); ``None`` si no hay mas
    # (F3-08). Sale tambien en las paginas pedidas por ``page``.
    next_cursor: Optional[str] = None


# ---------------------------------------------------------------------------
# Limpieza de reservas del portal (S6, paquete antiabuso, 2026-10-22)
# ---------------------------------------------------------------------------

RECENT_PORTAL_HOURS_DEFAULT = 72
RECENT_PORTAL_HOURS_MAX = 168
# Tope de filas del listado: una ola de reservas falsas se limpia por tandas.
RECENT_PORTAL_LIMIT = 200
BULK_CANCEL_MAX = 100
BULK_CANCEL_REASON_MAX = 200


class RecentPortalAppointment(BaseModel):
    """Un turno futuro activo que entro por el portal publico."""

    public_id: str
    # Snapshot de contacto del turno: lo que dejo quien reservo.
    client_name: str
    client_phone: Optional[str] = None
    service_name: str
    staff_name: str
    starts_at: datetime
    created_at: datetime
    status: AppointmentStatus


class RecentPortalResponse(BaseModel):
    items: List[RecentPortalAppointment]
    # Hay mas de ``RECENT_PORTAL_LIMIT``: se ven los mas nuevos.
    truncated: bool


AppointmentPublicId = Annotated[
    str, StringConstraints(min_length=1, max_length=64, pattern=PUBLIC_ID_PATTERN)
]


class BulkCancelRequest(BaseModel):
    """Cancelacion en bloque desde el panel (solo administradores)."""

    appointment_ids: List[AppointmentPublicId] = Field(
        ..., min_length=1, max_length=BULK_CANCEL_MAX
    )
    # Va al aviso al cliente ("Motivo: ...") y a la auditoria.
    reason: Optional[str] = Field(None, max_length=BULK_CANCEL_REASON_MAX)

    @field_validator("appointment_ids")
    @classmethod
    def ids_without_duplicates(cls, value: List[str]) -> List[str]:
        if len(set(value)) != len(value):
            raise ValueError("Hay turnos repetidos en la lista.")
        return value

    @field_validator("reason")
    @classmethod
    def clean_reason(cls, value: Optional[str]) -> Optional[str]:
        limpio = reject_control_chars(value)
        if limpio is None:
            return None
        return limpio.strip() or None


class BulkCancelSkipped(BaseModel):
    id: str
    # El ``error_code`` de la cancelacion de a uno (p. ej.
    # ``APPOINTMENT_ALREADY_CANCELLED``, ``APPOINTMENT_ALREADY_STARTED``),
    # ``NOT_FOUND`` si el turno no existe o es de otra tienda, o
    # ``CONCURRENT_MODIFICATION`` si perdio una carrera con otra transaccion.
    code: str


class BulkCancelResponse(BaseModel):
    cancelled: List[str]
    skipped: List[BulkCancelSkipped]
