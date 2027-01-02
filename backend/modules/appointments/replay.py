"""Repeticion idempotente de un turno creado o movido (#415).

La comparten el panel y el portal. Cada uno autoriza primero con sus reglas
(rol y duenio, o titular y OTP) y despues llama a ``require_same_operation``.
"""

from __future__ import annotations

from datetime import datetime

from core.exceptions import IdempotencyKeyReusedException
from core.idempotency import OperationReference
from core.utils import ensure_utc_aware
from modules.appointments.model import Appointment


def require_same_operation(
    reference: OperationReference,
    appointment: Appointment,
    *,
    subject_id: str,
    request: str,
    idempotency_key: str,
    starts_at: datetime,
) -> None:
    """409 ``IDEMPOTENCY_KEY_REUSED`` si la clave nombra otra operacion.

    Tienda, autor y pedido salen de la referencia. Una entrada del formato
    anterior no los trae (``None``): para ella quedan la clave y el inicio,
    que se comparan siempre contra el turno guardado.
    """
    if (
        reference.store_id not in (None, appointment.store_id)
        or reference.subject_id not in (None, subject_id)
        or reference.request not in (None, request)
        or appointment.idempotency_key != idempotency_key
        or ensure_utc_aware(appointment.starts_at) != ensure_utc_aware(starts_at)
    ):
        raise IdempotencyKeyReusedException()
