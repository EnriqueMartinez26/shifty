import re

import pytest
from redis.exceptions import RedisError, TimeoutError
from unittest.mock import AsyncMock

from core.idempotency import (
    idempotency_guard,
    idempotency_release,
    idempotency_save,
    read_reference,
)


@pytest.mark.asyncio
async def test_la_entrada_vieja_se_pisa_sin_revivirla_ni_estirar_su_vencimiento() -> (
    None
):
    """#415: la respuesta entera se reemplaza por la referencia. Con ``XX`` una
    entrada que vencio entre medio no vuelve; con ``KEEPTTL`` no dura mas."""
    redis = AsyncMock()

    reference = await read_reference(
        "vieja", {"public_id": "turno-1", "notes": "texto viejo"}, redis
    )

    assert (reference.public_id, reference.request) == ("turno-1", None)
    redis.set.assert_awaited_once()
    (clave, valor), opciones = redis.set.await_args
    assert clave == "idempotency:vieja"
    assert "texto viejo" not in valor
    assert opciones == {"xx": True, "keepttl": True}


@pytest.mark.asyncio
async def test_si_redis_cae_al_pisar_la_entrada_vieja_la_repeticion_sigue() -> None:
    redis = AsyncMock()
    redis.set.side_effect = TimeoutError("timeout")

    reference = await read_reference("vieja", {"public_id": "turno-1"}, redis)

    assert reference.public_id == "turno-1"


@pytest.mark.asyncio
async def test_idempotency_guard_fails_open_when_redis_times_out() -> None:
    redis = AsyncMock()
    redis.get.side_effect = TimeoutError("timeout")

    result = await idempotency_guard("booking-123", redis)

    assert result is None


@pytest.mark.asyncio
async def test_idempotency_release_and_save_swallow_redis_errors() -> None:
    redis = AsyncMock()
    redis.get.side_effect = TimeoutError("timeout")
    redis.setex.side_effect = TimeoutError("timeout")

    await idempotency_release("booking-123", redis)
    await idempotency_save("booking-123", {"ok": True}, redis)

    assert redis.get.await_count >= 1
    assert redis.setex.await_count == 1


@pytest.mark.asyncio
async def test_un_oserror_de_redis_tambien_es_fail_open() -> None:
    """AUD2-B7-14 (2026-09-20): la idempotencia leia "Redis caido" distinto.

    Sintoma: `core/idempotency.py` capturaba solo `RedisError`, mientras que
    `core/rate_limit.py` y cuatro modulos mas capturan `(RedisError, OSError)`.
    El mismo fallo -resolucion de nombres, socket cerrado antes de que redis-py
    lo envuelva- quedaba fail-open en el rate limit y 500 en la idempotencia,
    justo en las mutaciones que la idempotencia protege: el cliente reintenta
    un cobro contra un endpoint que en ese momento no tiene guarda. La regla 6
    documenta el fail-open, no el 500.
    """
    redis = AsyncMock()
    redis.get.side_effect = OSError("[Errno -2] Name or service not known")

    assert await idempotency_guard("booking-oserror", redis) is None


@pytest.mark.asyncio
async def test_save_y_release_tampoco_revientan_con_oserror() -> None:
    redis = AsyncMock()
    redis.get.side_effect = OSError("socket cerrado")
    redis.setex.side_effect = OSError("socket cerrado")

    await idempotency_release("booking-oserror", redis)
    await idempotency_save("booking-oserror", {"ok": True}, redis)

    assert redis.get.await_count >= 1
    assert redis.setex.await_count == 1


def test_el_criterio_de_redis_caido_se_define_una_sola_vez() -> None:
    """Las tres capas leen la MISMA tupla, no literales que se parecen.

    Que coincidan hoy por copia es lo que dejo de coincidir antes. El criterio
    vive en `core.redis` y los modulos que dependen del cliente lo importan.
    `core.availability_cache` entra en la lista porque AUD2-B7-03 le puso su
    propio `_REDIS_CAIDO = (RedisError, OSError)`: una cuarta copia del mismo
    criterio, escrita en paralelo a AUD2-B7-14. Los modulos de negocio que
    hablan con Redis (OTP, lockout de login, expiracion de retenciones)
    entran desde AUD2-POST-09: seguian con el literal (V-diff de B7-14b).
    """
    import inspect

    import core.availability_cache as availability_cache
    import core.idempotency as idempotency
    import core.rate_limit as rate_limit
    import modules.auth.service as auth_service
    import modules.otp.service as otp_service
    import modules.payments.jobs as payments_jobs
    from core.redis import REDIS_UNAVAILABLE_ERRORS

    assert REDIS_UNAVAILABLE_ERRORS == (RedisError, OSError)
    modulos = (
        idempotency,
        rate_limit,
        availability_cache,
        auth_service,
        otp_service,
        payments_jobs,
    )
    for modulo in modulos:
        fuente = inspect.getsource(modulo)
        assert "REDIS_UNAVAILABLE_ERRORS" in fuente, modulo.__name__
        assert "except RedisError" not in fuente, modulo.__name__
        assert "except (RedisError" not in fuente, modulo.__name__
        assert "(RedisError, OSError)" not in fuente, modulo.__name__
        # Ni un `except` que nombre a RedisError por su cuenta: el criterio se
        # importa, no se reescribe (tampoco como `except RedisError, OSError:`).
        assert not re.search(r"except\s+RedisError\b", fuente), modulo.__name__
