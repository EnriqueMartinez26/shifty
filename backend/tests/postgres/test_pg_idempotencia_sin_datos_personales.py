"""Reintentos simultaneos contra Postgres con la referencia de #415.

2027-01-02. N pedidos identicos a la vez, cada uno con su sesion: uno escribe y
los demas releen el turno ya commiteado. Ni un turno ni un cobro de mas, y la
respuesta releida es igual byte a byte (SQLite pierde la zona horaria).
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

import modules.notifications.tasks as tasks
import modules.payments.service as payments_service
from core.redis import get_redis
from main import app
from tests.integration.test_caracterizacion_alta_publica import _MercadoPago
from tests.integration.test_feature_flags_finance_and_public_privacy import (
    add_staff_schedule,
    auth_headers,
    create_service,
    create_staff,
)
from tests.integration.test_mails_al_cliente import Buzon
from tests.postgres.conftest import register_and_login

pytestmark = pytest.mark.postgres

RAFAGA = 10


async def _cuantos(owner: AsyncEngine, tabla: str) -> int:
    async with owner.connect() as conn:
        return int(
            (await conn.execute(text(f"select count(*) from {tabla}"))).scalar_one()
        )


def _una_sola(respuestas: list[Response], codigo: int) -> dict[str, Any]:
    assert [r.status_code for r in respuestas] == [codigo] * len(respuestas), [
        r.text for r in respuestas if r.status_code != codigo
    ]
    primera = dict(respuestas[0].json())
    assert all(r.json() == primera for r in respuestas)
    return primera


async def _referencias() -> list[dict[str, Any]]:
    redis = await app.dependency_overrides[get_redis]()
    return [
        json.loads(valor)
        for clave, valor in redis.store.items()
        if clave.startswith("idempotency:")
    ]


@pytest.mark.asyncio
async def test_la_rafaga_de_reintentos_no_duplica_turnos_ni_cobros(
    client: AsyncClient,
    app_sessions: async_sessionmaker[AsyncSession],
    owner_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tasks, "_send_email", Buzon())
    llamadas: list[str] = []
    monkeypatch.setattr(
        payments_service, "_mercadopago_api_request", _MercadoPago(llamadas)
    )
    store, token = await register_and_login(
        client, app_sessions, slug="pg-idem-415", email="pg-idem-415@demo.com"
    )
    headers = auth_headers(token)
    for verbo, ruta, cuerpo in (
        ("PATCH", "/stores/me", {"deposit_policy": "Se descuenta del total."}),
        ("PUT", "/stores/me/feature-flags", {"payments": True}),
        ("PUT", "/payments/gateway-config", {"access_token": "TEST-415-TOKEN"}),
    ):
        res = await client.request(verbo, ruta, headers=headers, json=cuerpo)
        assert res.status_code == 200, res.text
    con_sena = await create_service(
        client, token, deposit_mode="required", deposit_type="fixed", deposit_amount=500
    )
    staff = await create_staff(client, token, con_sena, email="pro-415@demo.com")
    dia = datetime.now(timezone.utc) + timedelta(days=5)
    await add_staff_schedule(client, token, staff, target_date=dia)
    slot = dia.replace(hour=11, minute=0, second=0, microsecond=0)
    turnos, cobros = [
        await _cuantos(owner_engine, tabla) for tabla in ("appointments", "payments")
    ]

    portal = {
        "store_public_id": store,
        "service_id": con_sena,
        "staff_id": staff,
        "starts_at": slot.isoformat(),
        "client_name": "Persona Sintetica",
        "client_phone": "+5491155551415",
        "client_email": "persona415@example.com",
        "notes": "comentario sintetico",
        "accepts_terms": True,
        "payment_method": "mercadopago",
        "idempotency_key": "pg-415-portal-0001",
    }
    reserva = _una_sola(
        await asyncio.gather(
            *(client.post("/public/appointments", json=portal) for _ in range(RAFAGA))
        ),
        201,
    )
    assert reserva["payment_link"]
    assert llamadas == ["mp:POST"]

    panel = {
        "service_id": con_sena,
        "staff_id": staff,
        "starts_at": (slot + timedelta(hours=1)).isoformat(),
        "client_name": "Otra Sintetica",
        "client_phone": "+5491155552415",
        "notes": "comentario del panel",
        "idempotency_key": "pg-415-panel-0001",
    }
    alta = _una_sola(
        await asyncio.gather(
            *(
                client.post("/appointments/", headers=headers, json=panel)
                for _ in range(RAFAGA)
            )
        ),
        201,
    )
    mover = {
        "new_starts_at": (slot + timedelta(hours=2)).isoformat(),
        "idempotency_key": "pg-415-mover-0001",
    }
    movido = _una_sola(
        await asyncio.gather(
            *(
                client.patch(
                    f"/appointments/{alta['public_id']}/reschedule",
                    headers=headers,
                    json=mover,
                )
                for _ in range(RAFAGA)
            )
        ),
        200,
    )

    # Reserva + alta + el turno movido; un solo cobro, el de la reserva.
    assert await _cuantos(owner_engine, "appointments") == turnos + 3
    assert await _cuantos(owner_engine, "payments") == cobros + 1
    referencias = await _referencias()
    assert {r["public_id"] for r in referencias} == {
        reserva["public_id"],
        alta["public_id"],
        movido["public_id"],
    }
    for referencia in referencias:
        assert set(referencia) == {
            "v",
            "public_id",
            "store_id",
            "subject_id",
            "request",
        }
