import asyncio
import hashlib
import hmac
import json
from dataclasses import asdict, dataclass
from typing import Any, cast

from redis.asyncio import Redis

import structlog

from core.exceptions import IdempotencyInProgressException
from core.redis import REDIS_UNAVAILABLE_ERRORS
from core.security import derive_key

PROCESSING_VALUE = "PROCESSING"
# La marca PROCESSING tiene que durar mas que el request que la toma: si vence
# antes, un reintento la gana y choca 409 contra la reserva que sigue en curso
# (R8-01). La reserva publica suma el presupuesto de MP
# (MERCADOPAGO_REQUEST_BUDGET_SECONDS: 8 s por defecto, < 25 s por validacion),
# la base y el mail en linea. El timeout del SMTP (10 s) es POR OPERACION de
# socket (conexion, STARTTLS, login, envio), no por mail: 60 s cubren el
# presupuesto maximo mas UN cuelgue del SMTP y la base, pero no un servidor
# que se cuelgue en varias operaciones seguidas; eso lo cierra mandar los
# mails por Celery (Fase 2). El costo de subirlo: un proceso que muere a mitad
# deja la clave tomada hasta un minuto (F1-04).
PROCESSING_TTL_MS = 60_000
RESULT_TTL_SECONDS = 86_400
MAX_WAIT_SECONDS = 10
REFERENCE_VERSION = 2
logger = structlog.get_logger()


@dataclass(frozen=True, slots=True)
class OperationReference:
    """Lo que Redis guarda de un turno creado o movido (#415, 2027-01-02).

    Solo ids y una huella: antes se guardaba la respuesta entera 24 horas
    (nombre, telefono, notas, respuestas del formulario), que sobrevivia a la
    anonimizacion y se devolvia sin volver a mirar los permisos. Quien repite
    relee el turno de la base y vuelve a autorizar.

    Un campo en ``None`` no se compara. En el portal la tienda y el titular
    van adentro de la huella y se releen de la base; en una entrada del
    formato anterior faltan los tres.
    """

    public_id: str
    store_id: str | None = None
    # Quien hizo la operacion: el usuario del panel o la ficha del cliente.
    subject_id: str | None = None
    request: str | None = None

    def to_cache(self) -> dict[str, Any]:
        return {"v": REFERENCE_VERSION, **asdict(self)}


def request_fingerprint(operation: str, payload: dict[str, Any]) -> str:
    """Huella del pedido, para no repetir la respuesta de otro distinto.

    HMAC con clave derivada y no un hash a secas: el pedido lleva telefono y
    nombre, que se adivinan probando.
    """
    body = json.dumps([operation, payload], sort_keys=True, separators=(",", ":"))
    return hmac.new(
        derive_key("idempotency-request"), body.encode("utf-8"), hashlib.sha256
    ).hexdigest()


async def read_reference(
    key: str, cached: dict[str, Any], redis: Redis
) -> OperationReference:
    """La referencia guardada en ``cached`` (lo que devolvio la guarda).

    Una entrada del formato anterior (la respuesta entera) vale como
    referencia al turno y nada mas: sus textos no se usan, y se pisa con la
    referencia sin estirarle el vencimiento.
    """
    if cached.get("v") == REFERENCE_VERSION:
        return OperationReference(
            public_id=cached["public_id"],
            store_id=cached["store_id"],
            subject_id=cached["subject_id"],
            request=cached["request"],
        )
    reference = OperationReference(public_id=str(cached["public_id"]))
    cache_key = f"idempotency:{key}"
    try:
        await redis.set(
            cache_key, json.dumps(reference.to_cache()), xx=True, keepttl=True
        )
    except REDIS_UNAVAILABLE_ERRORS as exc:
        _log_redis_fallback("read_reference", cache_key, exc)
    return reference


def _log_redis_fallback(operation: str, key: str, exc: Exception) -> None:
    # PV-22: solo el tipo; el texto de un error de redis-py puede repetir la
    # URL de conexion con la clave.
    logger.warning(
        "idempotency_redis_unavailable",
        operation=operation,
        key=key,
        error_type=type(exc).__name__,
    )


async def idempotency_guard(key: str, redis: Redis) -> dict[str, Any] | None:
    """
    Guarda de idempotencia usando Redis.
    - Si el resultado ya existe, lo devuelve.
    - Si es una petición nueva, bloquea el proceso.
    """
    cache_key = f"idempotency:{key}"
    waited = 0.0

    while waited <= MAX_WAIT_SECONDS:
        try:
            cached = await redis.get(cache_key)
            if cached and cached != PROCESSING_VALUE:
                if isinstance(cached, bytes):
                    cached = cached.decode("utf-8")
                return cast(dict[str, Any], json.loads(cached))

            if not cached:
                acquired = await redis.set(
                    cache_key, PROCESSING_VALUE, nx=True, px=PROCESSING_TTL_MS
                )
                if acquired:
                    return None
        except REDIS_UNAVAILABLE_ERRORS as exc:
            _log_redis_fallback("guard", cache_key, exc)
            return None

        await asyncio.sleep(0.25)
        waited += 0.25

    raise IdempotencyInProgressException()


async def idempotency_save(key: str, result: Any, redis: Redis) -> None:
    """Guarda el resultado exitoso para futuras peticiones idempotentes."""
    cache_key = f"idempotency:{key}"
    try:
        await redis.setex(cache_key, RESULT_TTL_SECONDS, json.dumps(result))
    except REDIS_UNAVAILABLE_ERRORS as exc:
        _log_redis_fallback("save", cache_key, exc)


async def idempotency_release(key: str, redis: Redis) -> None:
    """Libera una llave que quedó en PROCESSING tras una excepción controlada."""
    cache_key = f"idempotency:{key}"
    try:
        cached = await redis.get(cache_key)
        if cached in (PROCESSING_VALUE, PROCESSING_VALUE.encode("utf-8")):
            await redis.delete(cache_key)
    except REDIS_UNAVAILABLE_ERRORS as exc:
        _log_redis_fallback("release", cache_key, exc)
